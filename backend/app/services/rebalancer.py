"""Online bucket rebalancer (add / drain shard nodes without downtime).

For each bucket that changes owner:

1. ``SELECT ... FOR UPDATE`` on the bucket's ``shard_map`` row (primary).
   In-flight writers hold ``FOR SHARE`` on that row, so this waits for them
   to finish and blocks new writers to *this bucket only*. Reads continue
   from the old owner.
2. Copy every member-owned row of the bucket (parents before children) from
   the source shard to the target shard in one target transaction.
3. Verify row counts and a CRC32 checksum per table on both sides.
4. In the same primary transaction that holds the lock: repoint
   ``member_directory`` and the three locator tables, bump the bucket
   version and flip ``shard_map.shard_id``. COMMIT -> writers resume on the
   new owner.
5. After a grace period longer than the routers' map-cache TTL, delete the
   bucket's rows from the source.

Every step is journaled in ``rebalance_log``; a bucket whose move fails is
left on its source (the target copy is cleaned up) so the cluster is never
in a half-moved state.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections import Counter

from app.config import REBALANCE_SOURCE_GRACE_SECONDS, SHARD_NODES, TRACK_META_DB, VIRTUAL_BUCKETS
from app.database import node_cursor, shard_cursor
from app.services.resilience import REGISTRY
from app.services.sharding import parallel_map
from app.services.topology import SHARD_MAP

M = TRACK_META_DB

# Parent first so FKs are satisfied on insert; deletes rely on ON DELETE CASCADE.
TABLES = [
    ("Member", "MemberID", "MemberID"),
    ("TeamMember", "MemberID", "TeamID, MemberID"),
    ("PerformanceLog", "MemberID", "LogID"),
    ("MedicalRecord", "MemberID", "RecordID"),
    ("EquipmentIssue", "MemberID", "IssueID"),
]

_LOCATORS = ["performance_log_locator", "medical_record_locator", "equipment_issue_locator"]

_state_lock = threading.Lock()
_STATE: dict = {"running": False, "job_id": None, "plan": [], "done": 0, "failed": 0, "current": None, "error": None}


def plan_moves(target_shards: list[int]) -> list[dict]:
    """Minimal-movement plan: keep buckets where they are unless a shard is
    over its fair share or is being drained."""
    target_shards = sorted(set(target_shards))
    if not target_shards:
        raise ValueError("At least one target shard is required.")
    for shard in target_shards:
        if shard < 0 or shard >= len(SHARD_NODES):
            raise ValueError(f"Shard {shard} is not configured (SHARD_PORTS has {len(SHARD_NODES)} nodes).")

    current = SHARD_MAP.snapshot(force=True)["buckets"]
    base, extra = divmod(VIRTUAL_BUCKETS, len(target_shards))
    # Shards that already hold the most buckets get the +1 slots (less movement).
    load = Counter(shard for shard in current.values() if shard in target_shards)
    ranked = sorted(target_shards, key=lambda s: (-load.get(s, 0), s))
    quota = {shard: base + (1 if i < extra else 0) for i, shard in enumerate(ranked)}

    keep: dict[int, list[int]] = {shard: [] for shard in target_shards}
    to_move: list[tuple[int, int]] = []
    for bucket in sorted(current):
        owner = current[bucket]
        if owner in keep and len(keep[owner]) < quota[owner]:
            keep[owner].append(bucket)
        else:
            to_move.append((bucket, owner))

    moves = []
    for bucket, source in to_move:
        target = next(s for s in target_shards if len(keep[s]) < quota[s])
        keep[target].append(bucket)
        moves.append({"bucket": bucket, "source": source, "target": target})
    return moves


def _bucket_predicate(column: str) -> str:
    return f"MOD({column}, {VIRTUAL_BUCKETS}) = %s"


def _checksums(shard_id: int, bucket: int) -> dict[str, tuple[int, int]]:
    out = {}
    with shard_cursor(shard_id) as (_, db):
        for table, member_col, _ in TABLES:
            db.execute(f"SHOW COLUMNS FROM {table}")
            cols = [row["Field"] for row in db.fetchall()]
            concat = ", ".join(f"COALESCE(CAST(`{c}` AS CHAR), '#')" for c in cols)
            db.execute(
                f"SELECT COUNT(*) AS n, COALESCE(SUM(CRC32(CONCAT_WS('|', {concat}))), 0) AS crc "
                f"FROM {table} WHERE {_bucket_predicate(member_col)}",
                (bucket,),
            )
            row = db.fetchone()
            out[table] = (int(row["n"]), int(row["crc"]))
    return out


def _copy_bucket(source: int, target: int, bucket: int) -> tuple[dict[str, int], list[int]]:
    copied: dict[str, int] = {}
    snapshot: dict[str, tuple[list[str], list[tuple]]] = {}
    with shard_cursor(source) as (_, src):
        for table, member_col, order_by in TABLES:
            src.execute(f"SELECT * FROM {table} WHERE {_bucket_predicate(member_col)} ORDER BY {order_by}", (bucket,))
            rows = src.fetchall()
            cols = list(rows[0].keys()) if rows else []
            snapshot[table] = (cols, [tuple(r[c] for c in cols) for r in rows])

    with shard_cursor(target) as (_, dst):
        # Remove leftovers of an earlier aborted move (children cascade).
        dst.execute(f"DELETE FROM Member WHERE {_bucket_predicate('MemberID')}", (bucket,))
        for table, _, _ in TABLES:
            cols, values = snapshot[table]
            copied[table] = len(values)
            if not values:
                continue
            col_sql = ", ".join(f"`{c}`" for c in cols)
            ph = ", ".join(["%s"] * len(cols))
            dst.executemany(f"INSERT INTO {table} ({col_sql}) VALUES ({ph})", values)
    cols, members = snapshot["Member"]
    member_ids = [row[cols.index("MemberID")] for row in members] if members else []
    return copied, member_ids


def _delete_bucket(shard_id: int, bucket: int) -> None:
    with shard_cursor(shard_id) as (_, db):
        db.execute(f"DELETE FROM Member WHERE {_bucket_predicate('MemberID')}", (bucket,))


def _journal(job_id: str, move: dict, status: str, detail: str | None = None, rows: int | None = None,
             ms: float | None = None, pause_ms: float | None = None):
    try:
        with node_cursor("primary-meta") as (_, db):
            db.execute(
                f"""INSERT INTO {M}.rebalance_log (job_id, bucket_id, source_shard, target_shard, status, rows_moved, write_pause_ms, duration_ms, detail)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (job_id, move["bucket"], move["source"], move["target"], status, rows, pause_ms, ms, (detail or "")[:1000] or None),
            )
    except Exception:
        pass


def move_bucket(move: dict, job_id: str = "manual") -> dict:
    bucket, source, target = move["bucket"], move["source"], move["target"]
    started = time.perf_counter()
    with node_cursor("primary-meta") as (conn, meta):
        conn.mark_dirty()
        meta.execute("SET SESSION innodb_lock_wait_timeout = 30")
        meta.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        meta.execute(f"SELECT shard_id, version FROM {M}.shard_map WHERE bucket_id = %s FOR UPDATE", (bucket,))
        row = meta.fetchone()
        if row is None or int(row["shard_id"]) != source:
            raise RuntimeError(f"bucket {bucket} is no longer on shard {source}; re-plan")
        lock_acquired = time.perf_counter()

        try:
            copied, member_ids = _copy_bucket(source, target, bucket)
            copied_at = time.perf_counter()
            sums = parallel_map(lambda shard: _checksums(shard, bucket), [source, target])
            if sums[source] != sums[target]:
                raise RuntimeError(f"checksum mismatch for bucket {bucket}: {sums[source]} vs {sums[target]}")
            verified_at = time.perf_counter()
        except Exception:
            try:
                _delete_bucket(target, bucket)
            except Exception:
                pass
            raise

        # Repoint by explicit member ids so InnoDB uses the member_id indexes
        # and locks only this bucket's rows. (A MOD(member_id, 48) predicate
        # cannot use an index: the UPDATE scanned and X-locked every row of
        # the directory and locator tables, stalling writers in *all*
        # buckets until the flip committed.)
        for i in range(0, len(member_ids), 500):
            chunk = member_ids[i:i + 500]
            ph = ", ".join(["%s"] * len(chunk))
            meta.execute(f"UPDATE {M}.member_directory SET shard_id = %s WHERE member_id IN ({ph})", (target, *chunk))
            for locator in _LOCATORS:
                meta.execute(f"UPDATE {M}.{locator} SET shard_id = %s WHERE member_id IN ({ph})", (target, *chunk))
        meta.execute(
            f"UPDATE {M}.shard_map SET shard_id = %s, version = version + 1, updated_at = NOW(3) WHERE bucket_id = %s",
            (target, bucket),
        )
    # COMMIT happened on exiting the block: writers now see the new owner.
    committed_at = time.perf_counter()
    write_pause_ms = (committed_at - lock_acquired) * 1000
    phases = {
        "copy_ms": round((copied_at - lock_acquired) * 1000, 1),
        "verify_ms": round((verified_at - copied_at) * 1000, 1),
        "flip_ms": round((committed_at - verified_at) * 1000, 1),
    }
    SHARD_MAP.invalidate()

    time.sleep(REBALANCE_SOURCE_GRACE_SECONDS)
    _delete_bucket(source, bucket)

    rows = sum(copied.values())
    total_ms = (time.perf_counter() - started) * 1000
    REGISTRY.event("rebalance", f"bucket {bucket}: shard {source} -> {target} ({rows} rows, write pause {write_pause_ms:.0f} ms)")
    _journal(job_id, move, "DONE", json.dumps(phases), rows, total_ms, write_pause_ms)
    return {**move, "rows": copied, "write_pause_ms": round(write_pause_ms, 1), "phases": phases, "total_ms": round(total_ms, 1)}


def run_rebalance(target_shards: list[int]) -> dict:
    moves = plan_moves(target_shards)
    job_id = str(uuid.uuid4())[:8]
    with _state_lock:
        if _STATE["running"]:
            raise RuntimeError("A rebalance is already running.")
        _STATE.update(running=True, job_id=job_id, plan=moves, done=0, failed=0, current=None, error=None, results=[])
    REGISTRY.event("rebalance", f"job {job_id}: {len(moves)} bucket moves -> shards {sorted(set(target_shards))}")
    try:
        for move in moves:
            with _state_lock:
                _STATE["current"] = move
            try:
                result = move_bucket(move, job_id)
                with _state_lock:
                    _STATE["done"] += 1
                    _STATE["results"].append(result)
            except Exception as exc:
                _journal(job_id, move, "FAILED", str(exc))
                with _state_lock:
                    _STATE["failed"] += 1
                    _STATE["error"] = str(exc)
                REGISTRY.event("rebalance", f"bucket {move['bucket']} FAILED: {exc}")
    finally:
        with _state_lock:
            _STATE["running"] = False
            _STATE["current"] = None
    return status()


def start_rebalance_async(target_shards: list[int]) -> dict:
    moves = plan_moves(target_shards)
    if not moves:
        return {"started": False, "message": "Already balanced.", "plan": []}
    with _state_lock:
        if _STATE["running"]:
            raise RuntimeError("A rebalance is already running.")
    thread = threading.Thread(target=run_rebalance, args=(target_shards,), daemon=True, name="rebalancer")
    thread.start()
    return {"started": True, "plan": moves}


def status() -> dict:
    with _state_lock:
        state = dict(_STATE)
        results = list(state.get("results", []))
    state["results"] = results[-10:]
    state["total"] = len(state.get("plan", []))
    return state
