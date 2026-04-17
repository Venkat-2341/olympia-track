from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Iterable, Optional

from fastapi import HTTPException, Request

from app.config import SHARD_COUNT, SHARD_DEBUG, TRACK_META_DB, TRACK_SHARD_DBS
from app.database import get_shard_db_name, meta_cursor, shard_cursor


MEMBER_DIRECTORY_TABLE = "member_directory"
PERFORMANCE_LOCATOR_TABLE = "performance_log_locator"
MEDICAL_LOCATOR_TABLE = "medical_record_locator"
EQUIPMENT_ISSUE_LOCATOR_TABLE = "equipment_issue_locator"


def compute_shard_id(member_id: int) -> int:
    return member_id % SHARD_COUNT


def shard_ids() -> list[int]:
    return list(range(SHARD_COUNT))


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
    return record


def query_shard_all(shard_id: int, sql: str, params: tuple = ()) -> list[dict]:
    with shard_cursor(shard_id) as (_, db):
        db.execute(sql, params)
        return db.fetchall()


def query_shard_one(shard_id: int, sql: str, params: tuple = ()) -> dict | None:
    with shard_cursor(shard_id) as (_, db):
        db.execute(sql, params)
        return db.fetchone()


def fanout_rows(sql: str, params: tuple = (), shard_subset: Optional[Iterable[int]] = None) -> list[dict]:
    rows: list[dict] = []
    for shard_id in shard_subset or shard_ids():
        rows.extend(query_shard_all(shard_id, sql, params))
    return rows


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
    shard_id = compute_shard_id(member_id)
    return query_shard_one(
        shard_id,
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
        sql = (
            "SELECT MemberID, Name, Role, Gender, JoinDate "
            "FROM Member WHERE Role = 'Player'"
        )
    elif role == "Coach":
        sql = (
            "SELECT MemberID, Name, Role, Gender, JoinDate "
            "FROM Member WHERE Role IN ('Coach', 'Player')"
        )
    else:
        sql = "SELECT * FROM Member"
    rows = fanout_rows(sql)
    rows.sort(key=lambda row: row["MemberID"])
    stringify_dates(rows)
    return rows


def get_members_by_ids(member_ids: list[int]) -> list[dict]:
    grouped = group_member_ids_by_shard(member_ids)
    rows: list[dict] = []
    for shard_id, shard_member_ids in grouped.items():
        sql = f"""
            SELECT *
            FROM Member
            WHERE MemberID IN ({placeholders(shard_member_ids)})
        """
        rows.extend(query_shard_all(shard_id, sql, tuple(shard_member_ids)))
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


def coach_manages_member(coach_id: int, member_id: int) -> bool:
    shard_id = compute_shard_id(member_id)
    team_rows = query_shard_all(
        shard_id,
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

    member_ids: set[int] = set()
    sql = f"""
        SELECT DISTINCT MemberID
        FROM TeamMember
        WHERE TeamID IN ({placeholders(team_ids)})
    """
    for shard_id in shard_ids():
        for row in query_shard_all(shard_id, sql, tuple(team_ids)):
            member_ids.add(row["MemberID"])
    return sorted(member_ids)


def list_member_team_rows(member_id: int) -> list[dict]:
    shard_id = compute_shard_id(member_id)
    team_members = query_shard_all(
        shard_id,
        """
        SELECT TeamID, Position, IsCaptain
        FROM TeamMember
        WHERE MemberID = %s
        """,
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

    rows = []
    for team_member in team_members:
        team = team_lookup.get(team_member["TeamID"], {})
        rows.append({**team_member, **team})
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


def count_members_by_role() -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    sql = "SELECT Role, COUNT(*) AS c FROM Member GROUP BY Role"
    for row in fanout_rows(sql):
        counts[row["Role"]] += row["c"]
    return dict(counts)


def total_member_count() -> int:
    return sum(count_members_by_role().values())


def active_equipment_issue_totals() -> dict[int, int]:
    totals: dict[int, int] = defaultdict(int)
    sql = """
        SELECT EquipmentID, SUM(Quantity) AS issued
        FROM EquipmentIssue
        WHERE ReturnDate IS NULL
        GROUP BY EquipmentID
    """
    for row in fanout_rows(sql):
        totals[row["EquipmentID"]] += int(row["issued"] or 0)
    return dict(totals)


def active_equipment_issue_count() -> int:
    total = 0
    sql = "SELECT COUNT(*) AS c FROM EquipmentIssue WHERE ReturnDate IS NULL"
    for row in fanout_rows(sql):
        total += int(row["c"])
    return total


def list_issue_rows_for_member_ids(member_ids: Optional[list[int]], *, active_only: bool = False) -> list[dict]:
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
            equipment_lookup = {
                row["EquipmentID"]: row["EquipmentName"]
                for row in db.fetchall()
            }
        for row in rows:
            row["EquipmentName"] = equipment_lookup.get(row["EquipmentID"])
    rows.sort(key=lambda row: (row["IssueDate"], row["IssueID"]), reverse=True)
    stringify_dates(rows)
    return rows


def locator_lookup(track_db, table_name: str, id_column: str, value: int) -> dict | None:
    track_db.execute(
        f"SELECT * FROM {table_name} WHERE {id_column} = %s",
        (value,),
    )
    return track_db.fetchone()


def require_locator(track_db, table_name: str, id_column: str, value: int, detail: str) -> dict:
    row = locator_lookup(track_db, table_name, id_column, value)
    if not row:
        raise HTTPException(status_code=404, detail=detail)
    return row
