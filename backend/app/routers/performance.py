from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.auth.dependencies import get_current_user, require_admin_or_coach
from app.config import TRACK_META_DB
from app.database import get_auth_db, get_track_db, meta_cursor, shard_cursor
from app.services.audit import write_audit_log
from app.services.id_generation import allocate_global_id
from app.services.rbac import assert_coach_manages_member
from app.services.sharding import (
    PERFORMANCE_LOCATOR_TABLE,
    attach_debug_headers,
    compute_shard_id,
    fanout_rows,
    group_member_ids_by_shard,
    list_managed_member_ids,
    placeholders,
    query_shard_one,
    require_locator,
    require_member,
    shard_ids,
    stringify_dates,
)
from app.services.validation import humanize_db_error, parse_iso_date, validate_not_future

router = APIRouter()


class PerfLogCreate(BaseModel):
    log_id: Optional[int] = None
    member_id: int
    sport_id: int
    metric_name: str
    metric_value: float
    record_date: str


class PerfLogUpdate(BaseModel):
    sport_id: Optional[int] = None
    metric_name: Optional[str] = None
    metric_value: Optional[float] = None
    record_date: Optional[str] = None


def _validate_record_date(record_date: str) -> None:
    parsed_date = parse_iso_date(record_date, "Record date")
    validate_not_future(parsed_date, "Record date")


def _ensure_sport_exists(track_db, sport_id: int) -> None:
    track_db.execute("SELECT SportID FROM Sport WHERE SportID = %s", (sport_id,))
    if not track_db.fetchone():
        raise HTTPException(status_code=400, detail="Selected sport is not valid.")


def _get_performance_log_row(shard_id: int, log_id: int) -> dict | None:
    row = query_shard_one(
        shard_id,
        """
        SELECT pl.*, m.Name AS MemberName
        FROM PerformanceLog pl
        JOIN Member m ON pl.MemberID = m.MemberID
        WHERE pl.LogID = %s
        """,
        (log_id,),
    )
    _attach_sport_names([row] if row else [])
    return row


def _attach_sport_names(rows: list[dict]) -> None:
    sport_ids = sorted({row["SportID"] for row in rows if row})
    if not sport_ids:
        return
    with meta_cursor() as (_, db):
        db.execute(
            f"SELECT SportID, SportName FROM Sport WHERE SportID IN ({placeholders(sport_ids)})",
            tuple(sport_ids),
        )
        sport_lookup = {row["SportID"]: row["SportName"] for row in db.fetchall()}
    for row in rows:
        row["SportName"] = sport_lookup.get(row["SportID"])


def _list_logs(member_ids: Optional[list[int]] = None) -> list[dict]:
    sql = f"""
        SELECT pl.*, m.Name AS MemberName
        FROM PerformanceLog pl
        JOIN Member m ON pl.MemberID = m.MemberID
    """
    rows: list[dict] = []
    if member_ids is None:
        rows = fanout_rows(sql)
    elif member_ids:
        for shard_id, shard_member_ids in group_member_ids_by_shard(member_ids).items():
            rows.extend(
                fanout_rows(
                    sql + f" WHERE pl.MemberID IN ({placeholders(shard_member_ids)})",
                    tuple(shard_member_ids),
                    shard_subset=[shard_id],
                )
            )
    _attach_sport_names(rows)
    rows.sort(key=lambda row: (row["RecordDate"], row["LogID"]), reverse=True)
    stringify_dates(rows)
    return rows


@router.get(
    "/{log_id}",
    description="**Access:** Admin, Coach (restricted), Player (own only).\n\n"
    "- **Admin** can view any log.\n"
    "- **Coach** can only view logs for members on their teams.\n"
    "- **Player** can only view their own logs.",
)
def get_performance_log(
    log_id: int,
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    locator = require_locator(track_db, PERFORMANCE_LOCATOR_TABLE, "log_id", log_id, "Log not found")
    attach_debug_headers(request, target=locator["shard_id"])
    log = _get_performance_log_row(locator["shard_id"], log_id)
    if not log:
        raise HTTPException(status_code=404, detail="Log not found")

    if current_user["role"] == "Coach":
        assert_coach_manages_member(track_db, current_user, log["MemberID"])
    elif current_user["role"] == "Player" and current_user["member_id"] != log["MemberID"]:
        raise HTTPException(status_code=403, detail="Access denied")

    stringify_dates(log)
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "PerformanceLog",
        str(log_id),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "data": log}


@router.get(
    "",
    description="**Access:** Admin, Coach (filtered), Player (own only).\n\n"
    "- **Admin** sees all performance logs.\n"
    "- **Coach** sees logs only for members on their teams.\n"
    "- **Player** sees only their own logs.",
)
def list_performance_logs(
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    if current_user["role"] == "Admin":
        attach_debug_headers(request, fanout=shard_ids())
        rows = _list_logs()
    elif current_user["role"] == "Coach":
        managed_member_ids = list_managed_member_ids(current_user["member_id"])
        attach_debug_headers(request, fanout=group_member_ids_by_shard(managed_member_ids).keys())
        rows = _list_logs(managed_member_ids)
    else:
        attach_debug_headers(request, target=compute_shard_id(current_user["member_id"]))
        rows = _list_logs([current_user["member_id"]])

    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "PerformanceLog",
        None,
        "SUCCESS",
        {"count": len(rows)},
        ip,
    )
    return {"success": True, "data": rows}


@router.post(
    "",
    description="**Access:** Admin or Coach.\n\n"
    "- **Admin** can create logs for any member.\n"
    "- **Coach** can only create logs for members on their teams.",
)
def create_performance_log(
    body: PerfLogCreate,
    request: Request,
    current_user: dict = Depends(require_admin_or_coach),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    log_id = body.log_id
    try:
        _validate_record_date(body.record_date)
        _ensure_sport_exists(track_db, body.sport_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    require_member(body.member_id)
    assert_coach_manages_member(track_db, current_user, body.member_id)
    shard_id = compute_shard_id(body.member_id)
    attach_debug_headers(request, target=shard_id)

    try:
        log_id = allocate_global_id(track_db, "LogID", requested_id=log_id)
        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute(
                """
            INSERT INTO PerformanceLog
                (LogID, MemberID, SportID, MetricName, MetricValue, RecordDate)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
                (log_id, body.member_id, body.sport_id, body.metric_name, body.metric_value, body.record_date),
            )
        track_db.execute(
            f"""
            INSERT INTO {TRACK_META_DB}.{PERFORMANCE_LOCATOR_TABLE} (log_id, member_id, shard_id)
            VALUES (%s, %s, %s)
            """,
            (log_id, body.member_id, shard_id),
        )
    except Exception as exc:
        write_audit_log(
            auth_db,
            current_user["user_id"],
            current_user["username"],
            "INSERT",
            "PerformanceLog",
            str(log_id),
            "FAILURE",
            {"error": str(exc)},
            ip,
        )
        raise HTTPException(status_code=400, detail=humanize_db_error(exc)) from exc

    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "INSERT",
        "PerformanceLog",
        str(log_id),
        "SUCCESS",
        {"member_id": body.member_id, "metric": body.metric_name},
        ip,
    )
    return {"success": True, "message": "Performance log created", "data": {"log_id": log_id}}


@router.put(
    "/{log_id}",
    description="**Access:** Admin or Coach.\n\n"
    "- **Admin** can update any log.\n"
    "- **Coach** can only update logs for members on their teams.",
)
def update_performance_log(
    log_id: int,
    body: PerfLogUpdate,
    request: Request,
    current_user: dict = Depends(require_admin_or_coach),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    locator = require_locator(track_db, PERFORMANCE_LOCATOR_TABLE, "log_id", log_id, "Log not found")
    attach_debug_headers(request, target=locator["shard_id"])
    if current_user["role"] == "Coach":
        assert_coach_manages_member(track_db, current_user, locator["member_id"])

    fields = {key: value for key, value in body.model_dump().items() if value is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    if "record_date" in fields:
        try:
            _validate_record_date(fields["record_date"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "sport_id" in fields:
        _ensure_sport_exists(track_db, fields["sport_id"])

    col_map = {
        "sport_id": "SportID",
        "metric_name": "MetricName",
        "metric_value": "MetricValue",
        "record_date": "RecordDate",
    }
    set_clause = ", ".join(f"{col_map[key]} = %s" for key in fields)
    try:
        with shard_cursor(locator["shard_id"]) as (_, shard_db):
            shard_db.execute(
                f"UPDATE PerformanceLog SET {set_clause} WHERE LogID = %s",
                list(fields.values()) + [log_id],
            )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=humanize_db_error(exc)) from exc

    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "UPDATE",
        "PerformanceLog",
        str(log_id),
        "SUCCESS",
        fields,
        ip,
    )
    return {"success": True, "message": "Performance log updated"}


@router.delete(
    "/{log_id}",
    description="**Access:** Admin or Coach.\n\n"
    "- **Admin** can delete any log.\n"
    "- **Coach** can only delete logs for members on their teams.",
)
def delete_performance_log(
    log_id: int,
    request: Request,
    current_user: dict = Depends(require_admin_or_coach),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    locator = require_locator(track_db, PERFORMANCE_LOCATOR_TABLE, "log_id", log_id, "Log not found")
    attach_debug_headers(request, target=locator["shard_id"])
    if current_user["role"] == "Coach":
        assert_coach_manages_member(track_db, current_user, locator["member_id"])

    with shard_cursor(locator["shard_id"]) as (_, shard_db):
        shard_db.execute("DELETE FROM PerformanceLog WHERE LogID = %s", (log_id,))
    track_db.execute(
        f"DELETE FROM {TRACK_META_DB}.{PERFORMANCE_LOCATOR_TABLE} WHERE log_id = %s",
        (log_id,),
    )
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "DELETE",
        "PerformanceLog",
        str(log_id),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "message": f"Log {log_id} deleted"}
