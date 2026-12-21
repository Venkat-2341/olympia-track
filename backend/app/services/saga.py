"""Sagas for writes that span the primary and a shard server.

MySQL cannot run one ACID transaction across two servers without XA, so
multi-node writes are coordinated as sagas whose state lives in
``olympia_track.saga_log`` on the primary.

Pattern used everywhere ("shard first, commit on primary"):

1. ``begin()`` durably records the intent (status STARTED + payload).
2. The shard write runs (pinned to its bucket by the write guard).
3. The final primary transaction performs the primary-side writes **and**
   flips the saga to COMPLETED in the same transaction, guarded by
   ``WHERE status = 'STARTED'``. That makes completion atomic with the
   primary writes.

If the process dies between 2 and 3, the saga stays STARTED. The recovery
worker claims stale STARTED sagas with the same compare-and-set
(``STARTED -> COMPENSATING``), so a slow request and the recovery worker can
never both win: either the request commits, or recovery compensates and the
request's final commit fails cleanly.

Delete-style sagas use *forward recovery* instead: every step is
idempotent, so recovery simply re-runs the remaining steps.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Callable

from app.config import SAGA_RECOVERY_AFTER_SECONDS, TRACK_META_DB
from app.database import auth_cursor
from app.services.sharding import shard_write
from app.services.resilience import REGISTRY

log = logging.getLogger("saga")

SAGA_TABLE = f"{TRACK_META_DB}.saga_log"


class SagaConflict(RuntimeError):
    """The saga was claimed by the recovery worker before it could finish."""


@dataclass
class SagaDefinition:
    name: str
    recovery: str  # "backward" (compensate) or "forward" (re-run)
    handler: Callable[[dict], None]


_DEFINITIONS: dict[str, SagaDefinition] = {}


def register(name: str, recovery: str):
    def decorator(fn: Callable[[dict], None]):
        _DEFINITIONS[name] = SagaDefinition(name, recovery, fn)
        return fn
    return decorator


def begin(saga_type: str, payload: dict) -> str:
    saga_id = str(uuid.uuid4())
    with auth_cursor() as (_, db):
        db.execute(
            f"INSERT INTO {SAGA_TABLE} (saga_id, saga_type, status, payload) VALUES (%s, %s, 'STARTED', %s)",
            (saga_id, saga_type, json.dumps(payload, default=str)),
        )
    REGISTRY.incr(f"saga:{saga_type}:started")
    return saga_id


def complete_in(db, saga_id: str) -> None:
    """Mark the saga COMPLETED inside the caller's primary transaction."""
    db.execute(
        f"UPDATE {SAGA_TABLE} SET status = 'COMPLETED', updated_at = NOW(3) WHERE saga_id = %s AND status = 'STARTED'",
        (saga_id,),
    )
    if db.rowcount != 1:
        raise SagaConflict(f"saga {saga_id} was already recovered")


def update_payload(saga_id: str, payload: dict) -> None:
    with auth_cursor() as (_, db):
        db.execute(
            f"UPDATE {SAGA_TABLE} SET payload = %s, updated_at = NOW(3) WHERE saga_id = %s",
            (json.dumps(payload, default=str), saga_id),
        )


def mark(saga_id: str, status: str, error: str | None = None) -> None:
    with auth_cursor() as (_, db):
        db.execute(
            f"UPDATE {SAGA_TABLE} SET status = %s, error = %s, updated_at = NOW(3) WHERE saga_id = %s",
            (status, (error or "")[:1000] or None, saga_id),
        )


def abort(saga_id: str, saga_type: str, payload: dict, error: Exception) -> None:
    """Called by the request itself when a step failed: compensate now."""
    definition = _DEFINITIONS[saga_type]
    claimed = _claim(saga_id, "STARTED")
    if not claimed:
        return  # recovery worker already owns it
    try:
        if definition.recovery == "backward":
            if payload.get("shard_committed"):
                definition.handler(payload)
            mark(saga_id, "COMPENSATED", str(error))
            REGISTRY.incr(f"saga:{saga_type}:compensated")
        else:
            # forward sagas retry later; leave them claimable again
            mark(saga_id, "STARTED", str(error))
    except Exception as exc:  # leave for the recovery worker
        mark(saga_id, "FAILED", f"{error} | compensation failed: {exc}")
        REGISTRY.incr(f"saga:{saga_type}:failed")


def _claim(saga_id: str, from_status: str) -> bool:
    with auth_cursor() as (_, db):
        db.execute(
            f"UPDATE {SAGA_TABLE} SET status = 'COMPENSATING', attempts = attempts + 1, updated_at = NOW(3) "
            f"WHERE saga_id = %s AND status = %s",
            (saga_id, from_status),
        )
        return db.rowcount == 1


def recover_stale(older_than_seconds: int = SAGA_RECOVERY_AFTER_SECONDS) -> dict:
    """Finish or compensate sagas abandoned by crashed/killed requests."""
    with auth_cursor() as (_, db):
        db.execute(
            f"""
            SELECT saga_id, saga_type, status, payload
            FROM {SAGA_TABLE}
            WHERE status IN ('STARTED', 'FAILED', 'COMPENSATING')
              AND updated_at < NOW(3) - INTERVAL %s SECOND
              AND attempts < 20
            ORDER BY created_at
            LIMIT 100
            """,
            (older_than_seconds,),
        )
        stale = db.fetchall()

    summary = {"examined": len(stale), "compensated": 0, "rolled_forward": 0, "failed": 0}
    for row in stale:
        definition = _DEFINITIONS.get(row["saga_type"])
        if definition is None:
            continue
        if not _claim(row["saga_id"], row["status"]):
            continue
        payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        try:
            definition.handler(payload)
            final = "COMPENSATED" if definition.recovery == "backward" else "COMPLETED"
            mark(row["saga_id"], final, "recovered by saga worker")
            summary["compensated" if definition.recovery == "backward" else "rolled_forward"] += 1
            REGISTRY.event("saga", f"{row['saga_type']} {row['saga_id'][:8]} -> {final}")
        except Exception as exc:
            mark(row["saga_id"], "FAILED", str(exc))
            summary["failed"] += 1
    return summary


def saga_stats() -> dict:
    with auth_cursor() as (_, db):
        db.execute(f"SELECT saga_type, status, COUNT(*) AS n FROM {SAGA_TABLE} GROUP BY saga_type, status")
        rows = db.fetchall()
        db.execute(
            f"SELECT saga_id, saga_type, status, error, attempts, created_at, updated_at "
            f"FROM {SAGA_TABLE} WHERE status <> 'COMPLETED' ORDER BY updated_at DESC LIMIT 15"
        )
        recent = db.fetchall()
    for row in recent:
        row["created_at"] = str(row["created_at"])
        row["updated_at"] = str(row["updated_at"])
    return {"counts": rows, "open_or_failed": recent}


# ---------------------------------------------------------------------------
# Compensation / roll-forward handlers (must be idempotent)
# ---------------------------------------------------------------------------
_CHILD_TABLES = {
    "create_performance_log": ("PerformanceLog", "LogID", "log_id"),
    "create_medical_record": ("MedicalRecord", "RecordID", "record_id"),
    "create_equipment_issue": ("EquipmentIssue", "IssueID", "issue_id"),
}


@register("create_member", recovery="backward")
def _compensate_create_member(payload: dict) -> None:
    # Only an *orphan* is removed: a Member row with no directory entry. A
    # pre-existing member (e.g. the saga failed on a duplicate requested id)
    # always has a directory row and is never touched. Runs under the bucket
    # pin, routed to the *current* owner in case the bucket moved.
    member_id = payload.get("member_id")
    if member_id is None:
        return
    with shard_write(int(member_id)) as (_, _, db, primary_db):
        primary_db.execute(f"SELECT 1 AS x FROM {TRACK_META_DB}.member_directory WHERE member_id = %s", (member_id,))
        if primary_db.fetchone():
            return
        db.execute("DELETE FROM Member WHERE MemberID = %s", (member_id,))


def _make_child_compensator(saga_type: str):
    table, pk_col, payload_key = _CHILD_TABLES[saga_type]
    locator = {
        "create_performance_log": "performance_log_locator",
        "create_medical_record": "medical_record_locator",
        "create_equipment_issue": "equipment_issue_locator",
    }[saga_type]

    def compensate(payload: dict) -> None:
        if payload.get(payload_key) is None or payload.get("member_id") is None:
            return
        with shard_write(int(payload["member_id"])) as (_, _, db, primary_db):
            primary_db.execute(f"SELECT 1 AS x FROM {TRACK_META_DB}.{locator} WHERE {payload_key} = %s", (payload[payload_key],))
            if primary_db.fetchone():
                return  # has a locator -> not an orphan
            db.execute(f"DELETE FROM {table} WHERE {pk_col} = %s AND MemberID = %s", (payload[payload_key], payload["member_id"]))

    register(saga_type, recovery="backward")(compensate)


for _saga_type in _CHILD_TABLES:
    _make_child_compensator(_saga_type)


@register("delete_member", recovery="forward")
def _roll_forward_delete_member(payload: dict) -> None:
    from app.services.member_lifecycle import delete_member_everywhere

    delete_member_everywhere(int(payload["member_id"]))
