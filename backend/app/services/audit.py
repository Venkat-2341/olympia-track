import hashlib
import json
import logging
import os
import queue
import threading
from datetime import datetime, timezone

_log_path = os.path.join(os.path.dirname(__file__), "..", "..", "logs", "audit.log")

_log_path = os.path.abspath(_log_path)

_file_logger = logging.getLogger("audit")

_file_logger.setLevel(logging.INFO)

if not _file_logger.handlers:
    os.makedirs(os.path.dirname(_log_path), exist_ok=True)
    _handler = logging.FileHandler(_log_path, encoding="utf-8")
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _file_logger.addHandler(_handler)


def _compute_entry_hash(
    timestamp, user_id, username, action,
    table_name, record_id, status, details, ip_address, prev_hash,
) -> str:
    canonical = "|".join([
        str(timestamp),
        str(user_id or ""),
        str(username or ""),
        str(action),
        str(table_name or ""),
        str(record_id or ""),
        str(status),
        str(details or ""),
        str(ip_address or ""),
        str(prev_hash),
    ])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _AuditWriter:
    """Group commit for the audit hash chain.

    Every request appends an audit entry, and entries must be chained in
    order, so they serialise on ``audit_chain_head``. Committing each entry
    separately puts one fsync inside that global critical section, which
    capped the whole API at ~30 req/s on a Docker volume.

    Requests enqueue their entry and block until it is durable. A single
    writer thread drains everything that queued up meanwhile and appends the
    whole batch in ONE transaction (one head lock, one fsync). Same
    guarantee for the caller, throughput scales with the batch size. The
    head row lock still keeps the chain linear across processes and the
    DB-trigger writers.
    """

    MAX_BATCH = 500

    def __init__(self) -> None:
        self._queue: "queue.Queue[tuple]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.batches = 0
        self.entries = 0

    def _ensure_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        with self._lock:
            if not (self._thread and self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, daemon=True, name="audit-writer")
                self._thread.start()

    def submit(self, fields: tuple, timeout: float = 15.0) -> str:
        self._ensure_thread()
        done = threading.Event()
        slot: dict = {}
        self._queue.put((fields, done, slot))
        if not done.wait(timeout):
            raise RuntimeError("audit write timed out")
        if "error" in slot:
            raise slot["error"]
        return slot["hash"]

    def _run(self) -> None:
        while True:
            batch = [self._queue.get()]
            while len(batch) < self.MAX_BATCH:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            try:
                hashes = self._append(batch)
                for (_, done, slot), entry_hash in zip(batch, hashes):
                    slot["hash"] = entry_hash
                    done.set()
            except Exception as exc:  # report to every waiter, keep the thread alive
                for _, done, slot in batch:
                    slot["error"] = exc
                    done.set()

    def _append(self, batch: list) -> list[str]:
        from app.database import auth_cursor

        rows, hashes = [], []
        with auth_cursor() as (_, cur):
            cur.execute("SELECT last_hash FROM audit_chain_head WHERE id = 1 FOR UPDATE")
            head = cur.fetchone()
            prev_hash = head["last_hash"] if head else "0" * 64
            for (ts, user_id, username, action, table_name, record_id, status, details_str, ip), _, _ in batch:
                entry_hash = _compute_entry_hash(
                    ts, user_id, username, action, table_name, record_id, status, details_str, ip, prev_hash,
                )
                rows.append((ts, user_id, username, action, table_name, record_id, status, details_str, ip, prev_hash, entry_hash))
                hashes.append(entry_hash)
                prev_hash = entry_hash
            cur.executemany(
                """
                INSERT INTO audit_log
                    (timestamp, user_id, username, action, table_name, record_id,
                     status, details, ip_address, prev_hash, entry_hash)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                rows,
            )
            if head:
                cur.execute("UPDATE audit_chain_head SET last_hash = %s WHERE id = 1", (prev_hash,))
            else:
                cur.execute("INSERT INTO audit_chain_head (id, last_hash) VALUES (1, %s)", (prev_hash,))
        self.batches += 1
        self.entries += len(batch)
        for row in rows:
            _file_logger.info(f"{row[0]} | {row[2]} | {row[3]} | {row[4]} | {row[6]} | hash={row[10]}")
        return hashes


_WRITER = _AuditWriter()


def audit_writer_stats() -> dict:
    return {"batches": _WRITER.batches, "entries": _WRITER.entries,
            "avg_batch": round(_WRITER.entries / _WRITER.batches, 2) if _WRITER.batches else None}


def write_audit_log(
    db,
    user_id,
    username: str,
    action: str,
    table_name: str,
    record_id,
    status: str,
    details,
    ip_address: str,
) -> None:
    """Append one entry to the hash chain and wait until it is durable.

    Bug fixed: the original version read the latest ``entry_hash`` without
    a lock inside the request's transaction and serialised only with a
    process-local ``threading.Lock``. Concurrent requests could read the same
    previous hash, forking the chain so ``verify_audit_chain`` reported
    tampering that never happened. Entries are now appended under a row lock
    on ``audit_chain_head`` by a group-committing writer (see above).
    ``db`` is accepted for backwards compatibility but not used.
    """
    details_str = json.dumps(details, default=str) if details is not None else None
    now = datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%d %H:%M:%S") + f".{now.microsecond // 1000:03d}"
    _WRITER.submit((ts, user_id, username, action, table_name,
                    None if record_id is None else str(record_id), status, details_str, ip_address))


def verify_audit_chain(db) -> dict:
    db.execute("SELECT * FROM audit_log ORDER BY log_id ASC")
    entries = db.fetchall()
    prev_hash = "0" * 64
    for entry in entries:
        ts_val = entry["timestamp"]
        if hasattr(ts_val, "strftime"):
            _ms  = ts_val.microsecond // 1000
            ts_str = ts_val.strftime("%Y-%m-%d %H:%M:%S") + f".{_ms:03d}"
        else:
            ts_str = str(ts_val)
        if entry.get("prev_hash", prev_hash) != prev_hash:
            return {"intact": False, "tampered_at_log_id": entry["log_id"]}
        expected = _compute_entry_hash(
            ts_str, entry["user_id"], entry["username"],
            entry["action"], entry["table_name"], entry["record_id"],
            entry["status"], entry["details"], entry["ip_address"],
            prev_hash,
        )
        if expected != entry["entry_hash"]:
            return {"intact": False, "tampered_at_log_id": entry["log_id"]}
        prev_hash = entry["entry_hash"]
    return {"intact": True, "total_entries": len(entries)}
