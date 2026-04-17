from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.auth.dependencies import get_current_user, require_admin
from app.config import TRACK_META_DB
from app.database import get_auth_db, get_track_db, shard_cursor
from app.services.audit import write_audit_log
from app.services.id_generation import allocate_global_id
from app.services.rbac import assert_coach_manages_member
from app.services.sharding import (
    MEDICAL_LOCATOR_TABLE,
    attach_debug_headers,
    compute_shard_id,
    query_shard_all,
    query_shard_one,
    require_locator,
    require_member,
    stringify_dates,
)
from app.services.validation import (
    derive_medical_status,
    humanize_db_error,
    parse_iso_date,
)

router = APIRouter()


class MedicalCreate(BaseModel):
    record_id: Optional[int] = None
    member_id: int
    medical_condition: str
    diagnosis_date: str
    status: str
    recovery_date: Optional[str] = None


class MedicalUpdate(BaseModel):
    medical_condition: Optional[str] = None
    diagnosis_date: Optional[str] = None
    recovery_date: Optional[str] = None
    status: Optional[str] = None


def _validate_medical_payload(diagnosis_date: str, recovery_date: Optional[str], requested_status: str) -> str:
    parsed_diagnosis = parse_iso_date(diagnosis_date, "Diagnosis date")
    parsed_recovery = parse_iso_date(recovery_date, "Recovery date") if recovery_date else None
    return derive_medical_status(requested_status, parsed_diagnosis, parsed_recovery)


def _get_medical_record_row(shard_id: int, record_id: int) -> dict | None:
    return query_shard_one(
        shard_id,
        "SELECT * FROM MedicalRecord WHERE RecordID = %s",
        (record_id,),
    )


@router.get(
    "/record/{record_id}",
    description="**Access:** Admin, Coach (restricted), or the member themselves.\n\n"
    "- **Admin** can view any medical record.\n"
    "- **Coach** can only view records for members on their teams.\n"
    "- **Player** can only view their own medical records.",
)
def get_medical_record(
    record_id: int,
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    locator = require_locator(track_db, MEDICAL_LOCATOR_TABLE, "record_id", record_id, "Record not found")
    attach_debug_headers(request, target=locator["shard_id"])
    record = _get_medical_record_row(locator["shard_id"], record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Record not found")

    if current_user["role"] == "Admin":
        pass
    elif current_user["member_id"] == record["MemberID"]:
        pass
    elif current_user["role"] == "Coach":
        assert_coach_manages_member(
            track_db,
            current_user,
            record["MemberID"],
            detail="Coach can only view medical records of players on their teams.",
        )
    else:
        write_audit_log(
            auth_db,
            current_user["user_id"],
            current_user["username"],
            "SELECT",
            "MedicalRecord",
            str(record_id),
            "UNAUTHORIZED",
            {"reason": "not admin, not own record, not coach of player"},
            ip,
        )
        raise HTTPException(status_code=403, detail="Access denied")

    stringify_dates(record)
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "MedicalRecord",
        str(record_id),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "data": record}


@router.get(
    "/{member_id}",
    description="**Access:** Admin, Coach (restricted), or the member themselves.\n\n"
    "- **Admin** can view any member's medical records.\n"
    "- **Coach** can only view records for members on their teams.\n"
    "- **Player** can only view their own medical records.",
)
def get_medical_records(
    member_id: int,
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    if current_user["role"] != "Admin" and current_user["member_id"] != member_id:
        if current_user["role"] == "Coach":
            assert_coach_manages_member(
                track_db,
                current_user,
                member_id,
                detail="Coach can only view medical records of players on their teams.",
            )
        else:
            write_audit_log(
                auth_db,
                current_user["user_id"],
                current_user["username"],
                "SELECT",
                "MedicalRecord",
                str(member_id),
                "UNAUTHORIZED",
                {"reason": "not admin, not own record, not coach of player"},
                ip,
            )
            raise HTTPException(status_code=403, detail="Access denied")

    shard_id = compute_shard_id(member_id)
    attach_debug_headers(request, target=shard_id)
    rows = query_shard_all(
        shard_id,
        """
        SELECT *
        FROM MedicalRecord
        WHERE MemberID = %s
        ORDER BY DiagnosisDate DESC, RecordID DESC
        """,
        (member_id,),
    )
    stringify_dates(rows)
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "MedicalRecord",
        str(member_id),
        "SUCCESS",
        {"count": len(rows)},
        ip,
    )
    return {"success": True, "data": rows}


@router.post("", description="**Access:** Admin only.")
def create_medical_record(
    body: MedicalCreate,
    request: Request,
    current_user: dict = Depends(require_admin),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    record_id = body.record_id
    require_member(body.member_id)
    try:
        body.status = _validate_medical_payload(body.diagnosis_date, body.recovery_date, body.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    shard_id = compute_shard_id(body.member_id)
    attach_debug_headers(request, target=shard_id)
    try:
        record_id = allocate_global_id(track_db, "RecordID", requested_id=record_id)
        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute(
                """
            INSERT INTO MedicalRecord
                (RecordID, MemberID, MedicalCondition, DiagnosisDate, RecoveryDate, Status)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
                (
                    record_id,
                    body.member_id,
                    body.medical_condition,
                    body.diagnosis_date,
                    body.recovery_date,
                    body.status,
                ),
            )
        track_db.execute(
            f"""
            INSERT INTO {TRACK_META_DB}.{MEDICAL_LOCATOR_TABLE} (record_id, member_id, shard_id)
            VALUES (%s, %s, %s)
            """,
            (record_id, body.member_id, shard_id),
        )
    except Exception as exc:
        write_audit_log(
            auth_db,
            current_user["user_id"],
            current_user["username"],
            "INSERT",
            "MedicalRecord",
            str(record_id),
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
        "MedicalRecord",
        str(record_id),
        "SUCCESS",
        {"member_id": body.member_id, "condition": body.medical_condition},
        ip,
    )
    return {"success": True, "message": "Medical record created", "data": {"record_id": record_id}}


@router.put("/{record_id}", description="**Access:** Admin only.")
def update_medical_record(
    record_id: int,
    body: MedicalUpdate,
    request: Request,
    current_user: dict = Depends(require_admin),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    locator = require_locator(track_db, MEDICAL_LOCATOR_TABLE, "record_id", record_id, "Record not found")
    attach_debug_headers(request, target=locator["shard_id"])
    record = _get_medical_record_row(locator["shard_id"], record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Record not found")

    fields = {key: value for key, value in body.model_dump().items() if value is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")

    if any(key in fields for key in ("diagnosis_date", "recovery_date", "status")):
        try:
            fields["status"] = _validate_medical_payload(
                fields.get("diagnosis_date") or str(record["DiagnosisDate"]),
                fields.get("recovery_date") if "recovery_date" in fields else (
                    str(record["RecoveryDate"]) if record.get("RecoveryDate") else None
                ),
                fields.get("status") or record.get("Status", "Active"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    col_map = {
        "medical_condition": "MedicalCondition",
        "diagnosis_date": "DiagnosisDate",
        "recovery_date": "RecoveryDate",
        "status": "Status",
    }
    set_clause = ", ".join(f"{col_map[key]} = %s" for key in fields)
    try:
        with shard_cursor(locator["shard_id"]) as (_, shard_db):
            shard_db.execute(
                f"UPDATE MedicalRecord SET {set_clause} WHERE RecordID = %s",
                list(fields.values()) + [record_id],
            )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=humanize_db_error(exc)) from exc

    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "UPDATE",
        "MedicalRecord",
        str(record_id),
        "SUCCESS",
        fields,
        ip,
    )
    return {"success": True, "message": "Medical record updated"}


@router.delete("/{record_id}", description="**Access:** Admin only.")
def delete_medical_record(
    record_id: int,
    request: Request,
    current_user: dict = Depends(require_admin),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    locator = require_locator(track_db, MEDICAL_LOCATOR_TABLE, "record_id", record_id, "Record not found")
    attach_debug_headers(request, target=locator["shard_id"])
    with shard_cursor(locator["shard_id"]) as (_, shard_db):
        shard_db.execute("DELETE FROM MedicalRecord WHERE RecordID = %s", (record_id,))
    track_db.execute(
        f"DELETE FROM {TRACK_META_DB}.{MEDICAL_LOCATOR_TABLE} WHERE record_id = %s",
        (record_id,),
    )
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "DELETE",
        "MedicalRecord",
        str(record_id),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "message": f"Record {record_id} deleted"}
