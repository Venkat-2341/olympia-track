"""Shard-aware query router.

* Point reads/writes for a member go to exactly one shard, chosen through the
  bucket map (``services/topology.py``).
* Lookups by child-record id resolve through locator tables on the primary.
* Cross-shard reads ("scatter-gather") run **in parallel** on a shared thread
  pool and are merged in the service layer.
"""

from __future__ import annotations

import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Callable, Iterable, Optional

from fastapi import HTTPException, Request

import re

from app.config import FANOUT_WORKERS, SHARD_DEBUG, TRACK_META_DB, VIRTUAL_BUCKETS
from app.database import get_shard_db_name, meta_cursor, shard_cursor, shard_read_cursor
from app.services.resilience import REGISTRY
from app.services.topology import (
    SHARD_MAP,
    active_shard_ids,
    bucket_of,
    compute_shard_id,
    member_write_route,
)

MEMBER_DIRECTORY_TABLE = "member_directory"
PERFORMANCE_LOCATOR_TABLE = "performance_log_locator"
MEDICAL_LOCATOR_TABLE = "medical_record_locator"
EQUIPMENT_ISSUE_LOCATOR_TABLE = "equipment_issue_locator"

_FANOUT_POOL = ThreadPoolExecutor(max_workers=FANOUT_WORKERS, thread_name_prefix="fanout")

__all__ = [
    "bucket_of",
    "compute_shard_id",
]


def shard_ids() -> list[int]:
    """Shards that currently own at least one bucket."""
    return active_shard_ids()


def shard_db_name(shard_id: int) -> str:
    return get_shard_db_name(shard_id)


def meta_table(table_name: str) -> str:
    return f"{TRACK_META_DB}.{table_name}"


def placeholders(values: Iterable[object]) -> str:
    values = list(values)
    if not values:
        raise ValueError("At least one value is required.")
    return ", ".join(["%s"] * len(values))


def attach_debug_headers(
    request: Optional[Request],
    *,
    target: Optional[int] = None,
    fanout: Optional[Iterable[int]] = None,
) -> None:
    if request is None or not SHARD_DEBUG:
        return
    if target is not None:
        request.state.shard_target = str(target)
    if fanout is not None:
        request.state.shard_fanout = ",".join(str(shard_id) for shard_id in fanout)


def stringify_dates(record):
    if isinstance(record, list):
        for row in record:
            stringify_dates(row)
        return record
    if not isinstance(record, dict):
        return record
    for key, value in list(record.items()):
        if isinstance(value, (date, datetime)):
            record[key] = str(value)
        elif isinstance(value, Decimal):
            record[key] = float(value)
    return record


# ---------------------------------------------------------------------------
# Single-shard helpers
# ---------------------------------------------------------------------------
def query_shard_all(shard_id: int, sql: str, params: tuple = (), *, prefer_replica: bool = False) -> list[dict]:
    with shard_read_cursor(shard_id, prefer_replica=prefer_replica) as (_, db):
        db.execute(sql, params)
        return db.fetchall()


def query_shard_one(shard_id: int, sql: str, params: tuple = (), *, prefer_replica: bool = False) -> dict | None:
    with shard_read_cursor(shard_id, prefer_replica=prefer_replica) as (_, db):
        db.execute(sql, params)
        return db.fetchone()


@contextmanager
def shard_write(member_id: int):
    """Write cursor on the shard owning ``member_id``, pinned against rebalancing.

    Yields ``(shard_id, shard_conn, shard_cursor, primary_cursor)``. The shard
    transaction commits first (inner block), then the primary transaction
    (which also releases the bucket pin).
    """
    with member_write_route(member_id) as (shard_id, meta_db):
        with shard_cursor(shard_id) as (conn, db):
            yield shard_id, conn, db, meta_db


# ---------------------------------------------------------------------------
# Scatter-gather
# ---------------------------------------------------------------------------
def parallel_map(fn: Callable[[int], object], shard_subset: Iterable[int]) -> dict[int, object]:
    """Run ``fn(shard_id)`` on every shard concurrently; re-raise the first error."""
    targets = list(shard_subset)
    if len(targets) <= 1:
        return {shard_id: fn(shard_id) for shard_id in targets}
    started = time.perf_counter()
    futures = {shard_id: _FANOUT_POOL.submit(fn, shard_id) for shard_id in targets}
    results = {shard_id: future.result() for shard_id, future in futures.items()}
    REGISTRY.incr("fanout:queries")
    REGISTRY.observe("fanout", (time.perf_counter() - started) * 1000, ok=True)
    return results


_OWNED_TOKEN = re.compile(r"\{OWNED:([A-Za-z_.]+)\}")


def owned_predicate(shard_id: int, column: str) -> str:
    """SQL predicate selecting only rows in buckets this shard currently owns.

    During a bucket move the rows briefly exist on both the old and the new
    owner (copy -> flip -> delayed delete). Aggregates must therefore only
    count owned buckets, otherwise a fan-out would double count.
    """
    buckets = SHARD_MAP.buckets_of(shard_id)
    if not buckets:
        return "1 = 0"
    return f"MOD({column}, {VIRTUAL_BUCKETS}) IN ({', '.join(str(b) for b in buckets)})"


def scoped_sql(sql: str, shard_id: int) -> str:
    """Expand ``{OWNED:col}`` tokens into the shard's ownership predicate."""
    return _OWNED_TOKEN.sub(lambda m: owned_predicate(shard_id, m.group(1)), sql)


def _owned_rows(shard_id: int, rows: list[dict]) -> list[dict]:
    if not rows or "MemberID" not in rows[0]:
        return rows
    return [row for row in rows if SHARD_MAP.shard_for_member(row["MemberID"]) == shard_id]


def fanout_rows(
    sql: str,
    params: tuple = (),
    shard_subset: Optional[Iterable[int]] = None,
    *,
    prefer_replica: bool = False,
) -> list[dict]:
    """Scatter ``sql`` to the shards in parallel and gather the rows.

    Rows carrying a ``MemberID`` are filtered to the buckets each shard owns;
    aggregate queries should use ``{OWNED:<member column>}`` in their WHERE
    clause for the same guarantee.
    """
    targets = list(shard_subset) if shard_subset is not None else shard_ids()
    results = parallel_map(
        lambda shard_id: _owned_rows(
            shard_id,
            query_shard_all(shard_id, scoped_sql(sql, shard_id), params, prefer_replica=prefer_replica),
        ),
        targets,
    )
    rows: list[dict] = []
    for shard_id in targets:
        rows.extend(results[shard_id])
    return rows


def fanout_rows_sequential(sql: str, params: tuple = (), shard_subset: Optional[Iterable[int]] = None) -> list[dict]:
    """Old serial implementation, kept for the fan-out benchmark."""
    rows: list[dict] = []
    for shard_id in shard_subset if shard_subset is not None else shard_ids():
        rows.extend(query_shard_all(shard_id, sql, params))
    return rows


# ---------------------------------------------------------------------------
# Directory / members
# ---------------------------------------------------------------------------
def get_member_directory(track_db, member_id: int) -> dict | None:
    track_db.execute(
        f"SELECT * FROM {MEMBER_DIRECTORY_TABLE} WHERE member_id = %s",
        (member_id,),
    )
    return track_db.fetchone()


def get_member_directory_rows(track_db, member_ids: list[int]) -> dict[int, dict]:
    if not member_ids:
        return {}
    track_db.execute(
        f"""
        SELECT *
        FROM {MEMBER_DIRECTORY_TABLE}
        WHERE member_id IN ({placeholders(member_ids)})
        """,
        tuple(member_ids),
    )
    return {row["member_id"]: row for row in track_db.fetchall()}


def require_member_directory(track_db, member_id: int, detail: str = "Member not found") -> dict:
    row = get_member_directory(track_db, member_id)
    if not row:
        raise HTTPException(status_code=404, detail=detail)
    return row


def get_member(member_id: int) -> dict | None:
    return query_shard_one(
        compute_shard_id(member_id),
        "SELECT * FROM Member WHERE MemberID = %s",
        (member_id,),
    )


def require_member(member_id: int, detail: str = "Member not found") -> dict:
    row = get_member(member_id)
    if not row:
        raise HTTPException(status_code=404, detail=detail)
    return row


def list_members_for_role(role: str) -> list[dict]:
    if role == "Player":
        sql = "SELECT MemberID, Name, Role, Gender, JoinDate FROM Member WHERE Role = 'Player'"
    elif role == "Coach":
        sql = "SELECT MemberID, Name, Role, Gender, JoinDate FROM Member WHERE Role IN ('Coach', 'Player')"
    else:
        sql = "SELECT * FROM Member"
    rows = fanout_rows(sql)
    rows.sort(key=lambda row: row["MemberID"])
    stringify_dates(rows)
    return rows


def group_member_ids_by_shard(member_ids: Iterable[int]) -> dict[int, list[int]]:
    grouped: dict[int, list[int]] = defaultdict(list)
    seen: set[int] = set()
    for member_id in member_ids:
        if member_id in seen:
            continue
        seen.add(member_id)
        grouped[compute_shard_id(member_id)].append(member_id)
    return dict(grouped)


def get_members_by_ids(member_ids: list[int]) -> list[dict]:
    grouped = group_member_ids_by_shard(member_ids)

    def fetch(shard_id: int) -> list[dict]:
        ids = grouped[shard_id]
        return query_shard_all(
            shard_id,
            f"SELECT * FROM Member WHERE MemberID IN ({placeholders(ids)})",
            tuple(ids),
        )

    rows: list[dict] = []
    for shard_rows in parallel_map(fetch, grouped.keys()).values():
        rows.extend(shard_rows)
    rows.sort(key=lambda row: row["MemberID"])
    stringify_dates(rows)
    return rows


def coach_manages_member(coach_id: int, member_id: int) -> bool:
    team_rows = query_shard_all(
        compute_shard_id(member_id),
        "SELECT DISTINCT TeamID FROM TeamMember WHERE MemberID = %s",
        (member_id,),
    )
    team_ids = [row["TeamID"] for row in team_rows]
    if not team_ids:
        return False
    with meta_cursor() as (_, db):
        db.execute(
            f"""
            SELECT 1
            FROM Team
            WHERE CoachID = %s AND TeamID IN ({placeholders(team_ids)})
            LIMIT 1
            """,
            (coach_id, *team_ids),
        )
        return db.fetchone() is not None


def list_managed_member_ids(coach_id: int) -> list[int]:
    with meta_cursor() as (_, db):
        db.execute("SELECT TeamID FROM Team WHERE CoachID = %s", (coach_id,))
        team_ids = [row["TeamID"] for row in db.fetchall()]
    if not team_ids:
        return []
    sql = f"SELECT DISTINCT MemberID FROM TeamMember WHERE TeamID IN ({placeholders(team_ids)})"
    return sorted({row["MemberID"] for row in fanout_rows(sql, tuple(team_ids))})


def list_member_team_rows(member_id: int) -> list[dict]:
    team_members = query_shard_all(
        compute_shard_id(member_id),
        "SELECT TeamID, Position, IsCaptain FROM TeamMember WHERE MemberID = %s",
        (member_id,),
    )
    if not team_members:
        return []

    team_ids = [row["TeamID"] for row in team_members]
    with meta_cursor() as (_, db):
        db.execute(
            f"""
            SELECT t.TeamID, t.TeamName, s.SportName
            FROM Team t
            JOIN Sport s ON t.SportID = s.SportID
            WHERE t.TeamID IN ({placeholders(team_ids)})
            """,
            tuple(team_ids),
        )
        team_lookup = {row["TeamID"]: row for row in db.fetchall()}

    rows = [{**tm, **team_lookup.get(tm["TeamID"], {})} for tm in team_members]
    rows.sort(key=lambda row: row["TeamID"])
    stringify_dates(rows)
    return rows


def list_team_roster(team_id: int) -> list[dict]:
    sql = """
        SELECT tm.*, m.Name, m.Role, m.Email
        FROM TeamMember tm
        JOIN Member m ON tm.MemberID = m.MemberID
        WHERE tm.TeamID = %s
    """
    rows = fanout_rows(sql, (team_id,))
    rows.sort(key=lambda row: row["MemberID"])
    stringify_dates(rows)
    return rows


def count_members_by_role(*, prefer_replica: bool = True) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    sql = "SELECT Role, COUNT(*) AS c FROM Member WHERE {OWNED:MemberID} GROUP BY Role"
    for row in fanout_rows(sql, prefer_replica=prefer_replica):
        counts[row["Role"]] += row["c"]
    return dict(counts)


def total_member_count() -> int:
    return sum(count_members_by_role().values())


def active_equipment_issue_totals(*, prefer_replica: bool = False) -> dict[int, int]:
    totals: dict[int, int] = defaultdict(int)
    sql = """
        SELECT EquipmentID, SUM(Quantity) AS issued
        FROM EquipmentIssue
        WHERE ReturnDate IS NULL AND {OWNED:MemberID}
        GROUP BY EquipmentID
    """
    for row in fanout_rows(sql, prefer_replica=prefer_replica):
        totals[row["EquipmentID"]] += int(row["issued"] or 0)
    return dict(totals)


def active_equipment_issue_count() -> int:
    sql = "SELECT COUNT(*) AS c FROM EquipmentIssue WHERE ReturnDate IS NULL AND {OWNED:MemberID}"
    return sum(int(row["c"]) for row in fanout_rows(sql, prefer_replica=True))


def list_issue_rows_for_member_ids(member_ids: Optional[list[int]], *, active_only: bool = False) -> list[dict]:
    if member_ids is not None and not member_ids:
        return []
    where_clauses = []
    params: list[object] = []
    if member_ids is not None:
        where_clauses.append(f"ei.MemberID IN ({placeholders(member_ids)})")
        params.extend(member_ids)
    if active_only:
        where_clauses.append("ei.ReturnDate IS NULL")
    where_sql = " AND ".join(where_clauses) if where_clauses else "1 = 1"
    sql = f"""
        SELECT ei.*, m.Name AS MemberName
        FROM EquipmentIssue ei
        JOIN Member m ON ei.MemberID = m.MemberID
        WHERE {where_sql}
    """
    shard_subset = None
    if member_ids is not None:
        shard_subset = group_member_ids_by_shard(member_ids).keys()
    rows = fanout_rows(sql, tuple(params), shard_subset=shard_subset)
    equipment_ids = sorted({row["EquipmentID"] for row in rows})
    if equipment_ids:
        with meta_cursor() as (_, db):
            db.execute(
                f"""
                SELECT EquipmentID, EquipmentName
                FROM Equipment
                WHERE EquipmentID IN ({placeholders(equipment_ids)})
                """,
                tuple(equipment_ids),
            )
            equipment_lookup = {row["EquipmentID"]: row["EquipmentName"] for row in db.fetchall()}
        for row in rows:
            row["EquipmentName"] = equipment_lookup.get(row["EquipmentID"])
    rows.sort(key=lambda row: (row["IssueDate"], row["IssueID"]), reverse=True)
    stringify_dates(rows)
    return rows


def locator_lookup(track_db, table_name: str, id_column: str, value: int) -> dict | None:
    track_db.execute(f"SELECT * FROM {table_name} WHERE {id_column} = %s", (value,))
    return track_db.fetchone()


def require_locator(track_db, table_name: str, id_column: str, value: int, detail: str) -> dict:
    row = locator_lookup(track_db, table_name, id_column, value)
    if not row:
        raise HTTPException(status_code=404, detail=detail)
    return row
