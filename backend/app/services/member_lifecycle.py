"""Cross-server write flows, each implemented as a saga (see ``saga.py``)."""

from __future__ import annotations

from typing import Callable

from app.config import AUTH_DB_NAME, TRACK_META_DB
import os

from app.database import auth_cursor, shard_cursor
from app.services import saga
from app.services.id_generation import allocate_id
from app.services.sharding import (
    EQUIPMENT_ISSUE_LOCATOR_TABLE,
    MEDICAL_LOCATOR_TABLE,
    PERFORMANCE_LOCATOR_TABLE,
    shard_write,
)
from app.services.topology import member_write_route

M = TRACK_META_DB


class InjectedFault(RuntimeError):
    """Raised by the fault-injection hook used in the saga tests."""


def _crash_point(name: str) -> None:
    """Fault injection for tests: simulate the API dying after the shard
    commit but before the primary commit. Enabled only when
    ``FAULT_INJECTION=1`` and the request sets the matching flag."""
    if os.getenv("FAULT_INJECTION") == "1" and _FAULT.get(name):
        _FAULT[name] = False
        raise InjectedFault(f"injected crash after shard commit in {name}")


_FAULT: dict[str, bool] = {}


def arm_fault(name: str) -> None:
    _FAULT[name] = True


def create_member(*, member: dict, username: str, password_hash: str, requested_id: int | None) -> tuple[int, int]:
    """Create Member (shard) + users (auth) + member_directory (meta).

    Returns ``(member_id, shard_id)``.
    """
    member_id = allocate_id("MemberID", requested_id)
    payload = {"member_id": member_id, "username": username}
    saga_id = saga.begin("create_member", payload)
    try:
        with member_write_route(member_id) as (shard_id, primary_db):
            with shard_cursor(shard_id) as (_, shard_db):
                shard_db.execute(
                    """
                    INSERT INTO Member
                        (MemberID, Name, Image, Age, Email, ContactNumber, Gender, Role, JoinDate)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        member_id, member["name"], member.get("image"), member["age"], member["email"],
                        member["contact_number"], member["gender"], member["role"], member["join_date"],
                    ),
                )
                payload["shard_id"] = shard_id
                # Primary-side inserts run (and hit their UNIQUE checks)
                # before anything commits; the shard commits first, then the
                # primary commits the rows + saga completion atomically.
                primary_db.execute(
                    f"INSERT INTO {AUTH_DB_NAME}.users (username, password_hash, role, member_id) VALUES (%s, %s, %s, %s)",
                    (username, password_hash, member["role"], member_id),
                )
                primary_db.execute(
                    f"INSERT INTO {M}.member_directory (member_id, shard_id, name, role, email) VALUES (%s, %s, %s, %s, %s)",
                    (member_id, shard_id, member["name"], member["role"], member["email"]),
                )
            payload["shard_committed"] = True
            _crash_point("create_member")
            saga.complete_in(primary_db, saga_id)
    except InjectedFault:
        raise  # simulated process death: leave the saga for the recovery worker
    except Exception as exc:
        saga.abort(saga_id, "create_member", payload, exc)
        raise
    return member_id, payload["shard_id"]


def delete_member_everywhere(member_id: int) -> None:
    """Idempotent delete across primary + shard (forward-recoverable)."""
    with auth_cursor() as (_, db):
        db.execute(f"UPDATE {M}.Team SET CoachID = NULL WHERE CoachID = %s", (member_id,))
        db.execute(f"UPDATE {M}.Team SET CaptainID = NULL WHERE CaptainID = %s", (member_id,))
        for table in (PERFORMANCE_LOCATOR_TABLE, MEDICAL_LOCATOR_TABLE, EQUIPMENT_ISSUE_LOCATOR_TABLE, "member_directory"):
            db.execute(f"DELETE FROM {M}.{table} WHERE member_id = %s", (member_id,))
        db.execute(f"DELETE FROM {AUTH_DB_NAME}.users WHERE member_id = %s", (member_id,))
    with shard_write(member_id) as (_, _, shard_db, _):
        # FK ON DELETE CASCADE removes TeamMember / logs / records / issues.
        shard_db.execute("DELETE FROM Member WHERE MemberID = %s", (member_id,))


def delete_member(member_id: int) -> None:
    payload = {"member_id": member_id}
    saga_id = saga.begin("delete_member", payload)
    try:
        delete_member_everywhere(member_id)
        saga.mark(saga_id, "COMPLETED")
    except Exception as exc:
        # Leave it STARTED: the recovery worker rolls it forward.
        saga.mark(saga_id, "STARTED", str(exc))
        raise


_CHILD_SPECS = {
    "create_performance_log": ("LogID", PERFORMANCE_LOCATOR_TABLE, "log_id"),
    "create_medical_record": ("RecordID", MEDICAL_LOCATOR_TABLE, "record_id"),
    "create_equipment_issue": ("IssueID", EQUIPMENT_ISSUE_LOCATOR_TABLE, "issue_id"),
}


def create_child_record(
    saga_type: str,
    *,
    member_id: int,
    requested_id: int | None,
    write_row: Callable[[object, int], None],
    before_insert: Callable[[object], None] | None = None,
) -> tuple[int, int]:
    """Insert a member-owned row on its shard and its locator on the primary.

    ``write_row(shard_cursor, new_id)`` performs the shard INSERT.
    ``before_insert(primary_cursor)`` may run checks under the same primary
    transaction (e.g. equipment stock locking).
    """
    entity, locator_table, id_key = _CHILD_SPECS[saga_type]
    new_id = allocate_id(entity, requested_id)
    payload = {"member_id": member_id, id_key: new_id}
    saga_id = saga.begin(saga_type, payload)
    try:
        with member_write_route(member_id) as (shard_id, primary_db):
            if before_insert is not None:
                before_insert(primary_db)
            with shard_cursor(shard_id) as (_, shard_db):
                write_row(shard_db, new_id)
                payload["shard_id"] = shard_id
                primary_db.execute(
                    f"INSERT INTO {M}.{locator_table} ({id_key}, member_id, shard_id) VALUES (%s, %s, %s)",
                    (new_id, member_id, shard_id),
                )
            payload["shard_committed"] = True
            _crash_point(saga_type)
            saga.complete_in(primary_db, saga_id)
    except InjectedFault:
        raise
    except Exception as exc:
        saga.abort(saga_id, saga_type, payload, exc)
        raise
    return new_id, payload["shard_id"]


def delete_child_record(member_id: int, *, table: str, pk_col: str, pk: int, locator_table: str, locator_col: str) -> None:
    """Delete shard row and its locator under one bucket pin (shard first)."""
    with shard_write(member_id) as (_, _, shard_db, primary_db):
        shard_db.execute(f"DELETE FROM {table} WHERE {pk_col} = %s", (pk,))
        primary_db.execute(f"DELETE FROM {M}.{locator_table} WHERE {locator_col} = %s", (pk,))
