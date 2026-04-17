from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from typing import Optional

from app.auth.dependencies import get_current_user, require_admin
from app.config import TRACK_META_DB, TRACK_SHARD_DBS
from app.database import get_auth_db, get_cross_db, get_track_db, meta_cursor, shard_cursor
from app.services.audit import write_audit_log
from app.services.id_generation import allocate_global_id
from app.services.sharding import (
    MEDICAL_LOCATOR_TABLE,
    PERFORMANCE_LOCATOR_TABLE,
    attach_debug_headers,
    coach_manages_member,
    compute_shard_id,
    get_member,
    list_member_team_rows,
    list_members_for_role,
    meta_table,
    placeholders,
    query_shard_all,
    stringify_dates,
)
from app.services.validation import (
    humanize_db_error,
    normalize_contact_number,
    normalize_member_gender,
    parse_iso_date,
    validate_member_name,
)

router = APIRouter()


class MemberCreate(BaseModel):
    member_id: Optional[int] = None
    name: str
    age: int
    email: str
    contact_number: str
    gender: str
    role: str
    join_date: str
    image: Optional[str] = None
    username: str
    password: str


class MemberUpdate(BaseModel):
    name: Optional[str] = None
    age: Optional[int] = None
    email: Optional[str] = None
    contact_number: Optional[str] = None
    image: Optional[str] = None


def _ensure_admin(current_user: dict) -> None:
    if current_user["role"] != "Admin":
        raise HTTPException(status_code=403, detail="Access denied")


def _get_member_or_404(_track_db, member_id: int) -> dict:
    row = get_member(member_id)
    if not row:
        raise HTTPException(status_code=404, detail="Member not found")
    return row


def _can_view_member(current_user: dict, member_role: str, member_id: int) -> bool:
    if current_user["role"] == "Admin":
        return True
    if current_user["role"] == "Coach":
        if member_role == "Player":
            return True
        if member_role == "Coach":
            return current_user["member_id"] == member_id
        return False
    return current_user["member_id"] == member_id


def _member_performance_rows(member_id: int) -> list[dict]:
    shard_id = compute_shard_id(member_id)
    rows = query_shard_all(
        shard_id,
        """
        SELECT *
        FROM PerformanceLog
        WHERE MemberID = %s
        ORDER BY RecordDate DESC
        """,
        (member_id,),
    )
    sport_ids = sorted({row["SportID"] for row in rows})
    if sport_ids:
        with meta_cursor() as (_, db):
            db.execute(
                f"SELECT SportID, SportName FROM Sport WHERE SportID IN ({placeholders(sport_ids)})",
                tuple(sport_ids),
            )
            sport_lookup = {row["SportID"]: row["SportName"] for row in db.fetchall()}
        for row in rows:
            row["SportName"] = sport_lookup.get(row["SportID"])
    stringify_dates(rows)
    return rows


def _member_medical_rows(member_id: int) -> list[dict]:
    shard_id = compute_shard_id(member_id)
    rows = query_shard_all(
        shard_id,
        """
        SELECT *
        FROM MedicalRecord
        WHERE MemberID = %s
        ORDER BY DiagnosisDate DESC
        """,
        (member_id,),
    )
    stringify_dates(rows)
    return rows


@router.get(
    "",
    description="**Access:** Admin, Coach, Player.\n\n"
    "- **Admin** sees all members with full details.\n"
    "- **Coach** sees all Players and Coaches (limited fields).\n"
    "- **Player** sees only other Players (limited fields).",
)
def list_members(
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    attach_debug_headers(request, fanout=range(len(TRACK_SHARD_DBS)))
    rows = list_members_for_role(current_user["role"])
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "Member",
        None,
        "SUCCESS",
        {"count": len(rows)},
        ip,
    )
    return {"success": True, "data": rows}


@router.get(
    "/me",
    description="**Access:** Any authenticated user (Admin, Coach, Player). Returns the caller's own profile.",
)
def get_my_profile(
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    attach_debug_headers(request, target=compute_shard_id(current_user["member_id"]))
    member = _get_member_or_404(track_db, current_user["member_id"])
    stringify_dates(member)
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "Member",
        str(current_user["member_id"]),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "data": member}


@router.get(
    "/{member_id}",
    description="**Access:** Admin, Coach, Player (restricted).\n\n"
    "- **Admin** can view any member's full portfolio (teams, performance logs, medical records).\n"
    "- **Coach** can view any Player's profile; performance logs and medical records are only "
    "included if the member is on one of the coach's teams.\n"
    "- **Player** can only view their own portfolio.",
)
def get_member_portfolio(
    member_id: int,
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    target_shard = compute_shard_id(member_id)
    attach_debug_headers(request, target=target_shard)

    member = _get_member_or_404(track_db, member_id)
    if not _can_view_member(current_user, member["Role"], member_id):
        write_audit_log(
            auth_db,
            current_user["user_id"],
            current_user["username"],
            "SELECT",
            "Member",
            str(member_id),
            "UNAUTHORIZED",
            {"reason": "player accessing another member"},
            ip,
        )
        raise HTTPException(status_code=403, detail="Access denied")

    if member["Role"] == "Player":
        teams = list_member_team_rows(member_id)
    else:
        track_db.execute(
            f"""
            SELECT t.TeamID, t.TeamName, s.SportName
            FROM {meta_table("Team")} t
            JOIN {meta_table("Sport")} s ON t.SportID = s.SportID
            WHERE t.CoachID = %s
            ORDER BY t.TeamID
            """,
            (member_id,),
        )
        teams = track_db.fetchall()
        stringify_dates(teams)

    perf_logs: list[dict] = []
    medical: list[dict] = []
    coach_has_access = (
        current_user["role"] == "Coach"
        and coach_manages_member(current_user["member_id"], member_id)
    )

    if current_user["role"] == "Admin":
        perf_logs = _member_performance_rows(member_id)
        medical = _member_medical_rows(member_id)
    elif current_user["role"] == "Coach":
        if coach_has_access:
            perf_logs = _member_performance_rows(member_id)
            medical = _member_medical_rows(member_id)
    else:
        if current_user["member_id"] == member_id:
            perf_logs = _member_performance_rows(member_id)
            medical = _member_medical_rows(member_id)

    stringify_dates(member)
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "Member",
        str(member_id),
        "SUCCESS",
        None,
        ip,
    )
    return {
        "success": True,
        "role": member["Role"],
        "data": {
            "member": member,
            "teams": teams,
            "performance": perf_logs,
            "medical": medical,
        },
    }


@router.post(
    "",
    description="**Access:** Admin only.\n\n"
    "Creates a Member record on the routed shard and a linked User account.",
)
def create_member(
    body: MemberCreate,
    request: Request,
    current_user: dict = Depends(require_admin),
    cross_db=Depends(get_cross_db),
):
    """Create the member through the routed shard connection.

    Auth and metadata live on the primary connection; member rows live on the
    computed member shard, which may be a different MySQL port in IITGN setup.
    """
    import bcrypt

    ip = request.client.host if request.client else "unknown"
    _ensure_admin(current_user)
    if body.age <= 0:
        raise HTTPException(status_code=400, detail="Age must be a positive number.")
    try:
        member_name = validate_member_name(body.name)
        contact_number = normalize_contact_number(body.contact_number)
        gender = normalize_member_gender(body.gender)
        join_date = parse_iso_date(body.join_date, "Join date")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    member_id = body.member_id
    inserted_member_row = False
    try:
        member_id = allocate_global_id(cross_db, "MemberID", requested_id=member_id)
        shard_id = compute_shard_id(member_id)
        attach_debug_headers(request, target=shard_id)
        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute(
                """
                INSERT INTO Member
                    (MemberID, Name, Image, Age, Email, ContactNumber, Gender, Role, JoinDate)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    member_id,
                    member_name,
                    body.image,
                    body.age,
                    body.email,
                    contact_number,
                    gender,
                    body.role,
                    join_date.isoformat(),
                ),
            )
        inserted_member_row = True
        pw_hash = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt()).decode()
        cross_db.execute(
            "INSERT INTO users (username, password_hash, role, member_id) VALUES (%s, %s, %s, %s)",
            (body.username, pw_hash, body.role, member_id),
        )
        cross_db.execute(
            f"""
            INSERT INTO {TRACK_META_DB}.member_directory
                (member_id, shard_id, name, role, email)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (member_id, shard_id, member_name, body.role, body.email),
        )
    except Exception as exc:
        if inserted_member_row and member_id is not None:
            try:
                with shard_cursor(compute_shard_id(member_id)) as (_, cleanup_db):
                    cleanup_db.execute("DELETE FROM Member WHERE MemberID = %s", (member_id,))
            except Exception:
                pass
        write_audit_log(
            cross_db,
            current_user["user_id"],
            current_user["username"],
            "INSERT",
            "Member",
            str(member_id),
            "FAILURE",
            {"error": str(exc)},
            ip,
        )
        raise HTTPException(status_code=400, detail=humanize_db_error(exc)) from exc

    write_audit_log(
        cross_db,
        current_user["user_id"],
        current_user["username"],
        "INSERT",
        "Member",
        str(member_id),
        "SUCCESS",
        {"name": member_name, "role": body.role},
        ip,
    )
    body.member_id = member_id
    body.name = member_name
    body.contact_number = contact_number
    body.gender = gender
    body.join_date = join_date.isoformat()
    return {
        "success": True,
        "message": "Member created",
        "data": {"member_id": member_id, "member": body.model_dump()},
    }


@router.put(
    "/{member_id}",
    description="**Access:** Admin or the member themselves.\n\n"
    "- **Admin** can update any member's profile.\n"
    "- **Non-Admin** users can only update their own profile.",
)
def update_member(
    member_id: int,
    body: MemberUpdate,
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    if current_user["role"] != "Admin" and current_user["member_id"] != member_id:
        write_audit_log(
            auth_db,
            current_user["user_id"],
            current_user["username"],
            "UPDATE",
            "Member",
            str(member_id),
            "UNAUTHORIZED",
            {"reason": "not admin and not own profile"},
            ip,
        )
        raise HTTPException(status_code=403, detail="Access denied")

    _get_member_or_404(track_db, member_id)
    attach_debug_headers(request, target=compute_shard_id(member_id))

    fields = {key: value for key, value in body.model_dump().items() if value is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    if "age" in fields and fields["age"] <= 0:
        raise HTTPException(status_code=400, detail="Age must be a positive number.")
    if "name" in fields:
        try:
            fields["name"] = validate_member_name(fields["name"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "contact_number" in fields:
        try:
            fields["contact_number"] = normalize_contact_number(fields["contact_number"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    col_map = {
        "name": "Name",
        "age": "Age",
        "email": "Email",
        "contact_number": "ContactNumber",
        "image": "Image",
    }
    set_clause = ", ".join(f"{col_map[key]} = %s" for key in fields)
    values = list(fields.values()) + [member_id]
    try:
        shard_id = compute_shard_id(member_id)
        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute(
                f"UPDATE Member SET {set_clause} WHERE MemberID = %s",
                values,
            )
        directory_updates = []
        directory_values = []
        if "name" in fields:
            directory_updates.append("name = %s")
            directory_values.append(fields["name"])
        if "email" in fields:
            directory_updates.append("email = %s")
            directory_values.append(fields["email"])
        if directory_updates:
            track_db.execute(
                f"""
                UPDATE {TRACK_META_DB}.member_directory
                SET {", ".join(directory_updates)}
                WHERE member_id = %s
                """,
                directory_values + [member_id],
            )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=humanize_db_error(exc)) from exc

    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "UPDATE",
        "Member",
        str(member_id),
        "SUCCESS",
        fields,
        ip,
    )
    return {"success": True, "message": "Member updated"}


@router.delete(
    "/{member_id}",
    description="**Access:** Admin only.\n\n"
    "Deletes the Member record and linked User account.",
)
def delete_member(
    member_id: int,
    request: Request,
    current_user: dict = Depends(require_admin),
    cross_db=Depends(get_cross_db),
):
    """Delete member metadata/auth on primary DB and member row on its shard."""
    ip = request.client.host if request.client else "unknown"
    _ensure_admin(current_user)
    attach_debug_headers(request, target=compute_shard_id(member_id))

    shard_id = compute_shard_id(member_id)
    with shard_cursor(shard_id) as (_, shard_db):
        shard_db.execute(
            "SELECT MemberID FROM Member WHERE MemberID = %s",
            (member_id,),
        )
        existing_member = shard_db.fetchone()
    if not existing_member:
        raise HTTPException(status_code=404, detail="Member not found")

    cross_db.execute(
        f"UPDATE {TRACK_META_DB}.Team SET CoachID = NULL WHERE CoachID = %s",
        (member_id,),
    )
    cross_db.execute(
        f"UPDATE {TRACK_META_DB}.Team SET CaptainID = NULL WHERE CaptainID = %s",
        (member_id,),
    )
    cross_db.execute(
        f"DELETE FROM {TRACK_META_DB}.{PERFORMANCE_LOCATOR_TABLE} WHERE member_id = %s",
        (member_id,),
    )
    cross_db.execute(
        f"DELETE FROM {TRACK_META_DB}.{MEDICAL_LOCATOR_TABLE} WHERE member_id = %s",
        (member_id,),
    )
    cross_db.execute(
        f"DELETE FROM {TRACK_META_DB}.equipment_issue_locator WHERE member_id = %s",
        (member_id,),
    )
    cross_db.execute(
        f"DELETE FROM {TRACK_META_DB}.member_directory WHERE member_id = %s",
        (member_id,),
    )
    cross_db.execute("DELETE FROM users WHERE member_id = %s", (member_id,))
    with shard_cursor(shard_id) as (_, shard_db):
        shard_db.execute("DELETE FROM Member WHERE MemberID = %s", (member_id,))
    write_audit_log(
        cross_db,
        current_user["user_id"],
        current_user["username"],
        "DELETE",
        "Member",
        str(member_id),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "message": f"Member {member_id} deleted"}
