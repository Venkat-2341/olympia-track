from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth.dependencies import get_current_user, require_admin_or_coach
from app.database import get_auth_db, get_track_db, shard_cursor
from app.services.audit import write_audit_log
from app.services.sharding import (
    MEMBER_DIRECTORY_TABLE,
    attach_debug_headers,
    compute_shard_id,
    get_member_directory_rows,
    group_member_ids_by_shard,
    list_team_roster,
    shard_ids,
    stringify_dates,
)
from app.services.validation import humanize_db_error, parse_iso_date

router = APIRouter()


class TeamMemberEntry(BaseModel):
    member_id: int
    position: Optional[str] = None


class TeamCreate(BaseModel):
    team_id: Optional[int] = None
    team_name: str
    sport_id: int
    formed_date: str
    coach_id: Optional[int] = None
    captain_id: Optional[int] = None
    members: list[TeamMemberEntry] = Field(default_factory=list)


class TeamUpdate(BaseModel):
    team_name: Optional[str] = None
    sport_id: Optional[int] = None
    formed_date: Optional[str] = None
    coach_id: Optional[int] = None
    captain_id: Optional[int] = None
    members: Optional[list[TeamMemberEntry]] = None


def _get_team_or_404(track_db, team_id: int) -> dict:
    track_db.execute(
        f"""
        SELECT t.*, s.SportName, md.name AS CoachName
        FROM Team t
        JOIN Sport s ON t.SportID = s.SportID
        LEFT JOIN {MEMBER_DIRECTORY_TABLE} md ON t.CoachID = md.member_id
        WHERE t.TeamID = %s
        """,
        (team_id,),
    )
    row = track_db.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Team not found")
    return row


def _validate_team_fields(track_db, *, sport_id=None, coach_id=None, formed_date=None) -> None:
    if coach_id is not None:
        track_db.execute(
            f"SELECT role FROM {MEMBER_DIRECTORY_TABLE} WHERE member_id = %s",
            (coach_id,),
        )
        coach = track_db.fetchone()
        if not coach or coach["role"] != "Coach":
            raise HTTPException(status_code=400, detail="Selected coach is not valid.")
    if formed_date:
        formed = parse_iso_date(formed_date, "Formed date")
        if formed > datetime.now().date():
            raise HTTPException(status_code=400, detail="Formed date cannot be in the future.")
    if sport_id is not None:
        track_db.execute("SELECT SportID FROM Sport WHERE SportID = %s", (sport_id,))
        if not track_db.fetchone():
            raise HTTPException(status_code=400, detail="Selected sport is not valid.")


def _normalize_members(members: Optional[list[TeamMemberEntry]]) -> list[TeamMemberEntry]:
    if not members:
        return []
    normalized: list[TeamMemberEntry] = []
    seen: set[int] = set()
    for entry in members:
        if entry.member_id in seen:
            raise HTTPException(status_code=400, detail="Duplicate member IDs are not allowed.")
        seen.add(entry.member_id)
        normalized.append(entry)
    return normalized


def _extract_member_ids(members: list[TeamMemberEntry]) -> list[int]:
    return [entry.member_id for entry in members]


def _validate_team_members(track_db, member_ids: list[int], captain_id: Optional[int]) -> None:
    if captain_id is not None and captain_id not in member_ids:
        raise HTTPException(status_code=400, detail="Captain ID must belong to a member in the team.")
    if not member_ids:
        return

    rows = get_member_directory_rows(track_db, member_ids)
    missing_ids = [member_id for member_id in member_ids if member_id not in rows]
    if missing_ids:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid member ID(s): {', '.join(str(member_id) for member_id in missing_ids)}",
        )

    invalid_member_ids = [
        member_id for member_id in member_ids if rows[member_id]["role"] != "Player"
    ]
    if invalid_member_ids:
        raise HTTPException(
            status_code=400,
            detail=(
                "Team members must be players. Invalid member ID(s): "
                + ", ".join(str(member_id) for member_id in invalid_member_ids)
            ),
        )


def _existing_team_members(track_db, team_id: int) -> dict[int, dict]:
    existing: dict[int, dict] = {}
    for shard_id in shard_ids():
        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute(
                """
            SELECT MemberID, JoinDate, Position, IsCaptain
            FROM TeamMember
            WHERE TeamID = %s
            """,
                (team_id,),
            )
            rows = shard_db.fetchall()
        for row in rows:
            row["shard_id"] = shard_id
            existing[row["MemberID"]] = row
    return existing


def _sync_team_members(
    track_db,
    team_id: int,
    members: list[TeamMemberEntry],
    captain_id: Optional[int],
    join_date: str,
) -> None:
    existing_rows = _existing_team_members(track_db, team_id)
    member_ids = _extract_member_ids(members)
    target_member_ids = set(member_ids)

    for member_id, row in existing_rows.items():
        if member_id in target_member_ids:
            continue
        with shard_cursor(row["shard_id"]) as (_, shard_db):
            shard_db.execute(
                "DELETE FROM TeamMember WHERE TeamID = %s AND MemberID = %s",
                (team_id, member_id),
            )

    for entry in members:
        shard_id = compute_shard_id(entry.member_id)
        position = entry.position.strip() if entry.position else None
        is_captain = entry.member_id == captain_id
        existing_row = existing_rows.get(entry.member_id)

        if existing_row and existing_row["shard_id"] != shard_id:
            with shard_cursor(existing_row["shard_id"]) as (_, shard_db):
                shard_db.execute(
                    "DELETE FROM TeamMember WHERE TeamID = %s AND MemberID = %s",
                    (team_id, entry.member_id),
                )
            existing_row = None

        if existing_row:
            with shard_cursor(shard_id) as (_, shard_db):
                shard_db.execute(
                    """
                UPDATE TeamMember
                SET Position = %s, IsCaptain = %s
                WHERE TeamID = %s AND MemberID = %s
                """,
                    (position, is_captain, team_id, entry.member_id),
                )
            continue

        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute(
                """
            INSERT INTO TeamMember
                (TeamID, MemberID, JoinDate, Position, IsCaptain)
            VALUES (%s, %s, %s, %s, %s)
            """,
                (team_id, entry.member_id, join_date, position, is_captain),
            )


def _update_captain_flags(track_db, team_id: int, captain_id: Optional[int]) -> None:
    for shard_id in shard_ids():
        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute(
                "UPDATE TeamMember SET IsCaptain = FALSE WHERE TeamID = %s",
                (team_id,),
            )
    if captain_id is not None:
        with shard_cursor(compute_shard_id(captain_id)) as (_, shard_db):
            shard_db.execute(
                """
            UPDATE TeamMember
            SET IsCaptain = TRUE
            WHERE TeamID = %s AND MemberID = %s
            """,
                (team_id, captain_id),
            )


@router.get("", description="**Access:** Any authenticated user (Admin, Coach, Player). Lists all teams.")
def list_teams(
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    track_db.execute(
        f"""
        SELECT t.*, s.SportName, md.name AS CoachName
        FROM Team t
        JOIN Sport s ON t.SportID = s.SportID
        LEFT JOIN {MEMBER_DIRECTORY_TABLE} md ON t.CoachID = md.member_id
        ORDER BY t.TeamID
        """
    )
    rows = track_db.fetchall()
    stringify_dates(rows)
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "Team",
        None,
        "SUCCESS",
        {"count": len(rows)},
        ip,
    )
    return {"success": True, "data": rows}


@router.get(
    "/{team_id}",
    description="**Access:** Any authenticated user (Admin, Coach, Player).\n\n"
    "Returns team details, roster, and events. **Player** users cannot see other members' email addresses.",
)
def get_team(
    team_id: int,
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    attach_debug_headers(request, fanout=shard_ids())
    team = _get_team_or_404(track_db, team_id)
    roster = list_team_roster(team_id)
    if current_user["role"] == "Player":
        for row in roster:
            if row.get("MemberID") != current_user["member_id"]:
                row.pop("Email", None)

    track_db.execute(
        """
        SELECT e.EventID, e.EventName, e.EventDate, e.StartTime, e.EndTime, e.Status,
               e.Round, e.TournamentID, trn.TournamentName, v.VenueName
        FROM Participation p
        JOIN Event e ON p.EventID = e.EventID
        LEFT JOIN Tournament trn ON e.TournamentID = trn.TournamentID
        LEFT JOIN Venue v ON e.VenueID = v.VenueID
        WHERE p.TeamID = %s
        ORDER BY e.EventDate DESC, e.StartTime DESC
        """,
        (team_id,),
    )
    events = track_db.fetchall()
    stringify_dates(team)
    stringify_dates(events)
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "SELECT",
        "Team",
        str(team_id),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "data": {"team": team, "roster": roster, "events": events}}


@router.post(
    "",
    description="**Access:** Admin or Coach.\n\n"
    "- **Admin** can create a team with any coach.\n"
    "- **Coach** can only create teams assigned to themselves (coach_id must be self or omitted).",
)
def create_team(
    body: TeamCreate,
    request: Request,
    current_user: dict = Depends(require_admin_or_coach),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    if current_user["role"] == "Coach":
        if body.coach_id is None:
            body.coach_id = current_user["member_id"]
        elif body.coach_id != current_user["member_id"]:
            raise HTTPException(status_code=403, detail="Coach can only create teams assigned to themselves.")

    _validate_team_fields(
        track_db,
        sport_id=body.sport_id,
        coach_id=body.coach_id,
        formed_date=body.formed_date,
    )
    members = _normalize_members(body.members)
    member_ids = _extract_member_ids(members)
    _validate_team_members(track_db, member_ids, body.captain_id)

    team_id = body.team_id
    if team_id is None:
        track_db.execute("SELECT COALESCE(MAX(TeamID), 0) + 1 AS nid FROM Team")
        team_id = track_db.fetchone()["nid"]

    if member_ids:
        attach_debug_headers(request, fanout=group_member_ids_by_shard(member_ids).keys())
    try:
        track_db.execute(
            """
            INSERT INTO Team (TeamID, TeamName, CoachID, CaptainID, SportID, FormedDate)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (team_id, body.team_name, body.coach_id, body.captain_id, body.sport_id, body.formed_date),
        )
        _sync_team_members(track_db, team_id, members, body.captain_id, body.formed_date)
    except Exception as exc:
        write_audit_log(
            auth_db,
            current_user["user_id"],
            current_user["username"],
            "INSERT",
            "Team",
            str(team_id),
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
        "Team",
        str(team_id),
        "SUCCESS",
        {"name": body.team_name},
        ip,
    )
    return {"success": True, "message": "Team created", "data": {"team_id": team_id}}


@router.put(
    "/{team_id}",
    description="**Access:** Admin or Coach.\n\n"
    "- **Admin** can update any team.\n"
    "- **Coach** can only update teams they manage (team.CoachID must match the current user).",
)
def update_team(
    team_id: int,
    body: TeamUpdate,
    request: Request,
    current_user: dict = Depends(require_admin_or_coach),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    team = _get_team_or_404(track_db, team_id)
    if current_user["role"] == "Coach" and team["CoachID"] != current_user["member_id"]:
        raise HTTPException(status_code=403, detail="Coach can only update their own teams")

    fields = body.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")

    target_coach_id = fields.get("coach_id", team["CoachID"])
    if current_user["role"] == "Coach" and target_coach_id != current_user["member_id"]:
        raise HTTPException(status_code=403, detail="Coach cannot reassign a team to another coach.")

    _validate_team_fields(
        track_db,
        sport_id=fields.get("sport_id"),
        coach_id=fields.get("coach_id"),
        formed_date=fields.get("formed_date"),
    )

    members: Optional[list[TeamMemberEntry]] = None
    if "members" in fields:
        members = _normalize_members(
            [TeamMemberEntry(**entry) if isinstance(entry, dict) else entry for entry in fields["members"]]
        )
        member_ids = _extract_member_ids(members)
        _validate_team_members(track_db, member_ids, fields.get("captain_id", team["CaptainID"]))
        if member_ids:
            attach_debug_headers(request, fanout=group_member_ids_by_shard(member_ids).keys())
    elif "captain_id" in fields:
        current_member_ids = sorted(_existing_team_members(track_db, team_id))
        _validate_team_members(track_db, current_member_ids, fields["captain_id"])

    col_map = {
        "team_name": "TeamName",
        "sport_id": "SportID",
        "formed_date": "FormedDate",
        "coach_id": "CoachID",
        "captain_id": "CaptainID",
    }
    db_fields = {key: value for key, value in fields.items() if key in col_map}
    try:
        if db_fields:
            set_clause = ", ".join(f"{col_map[key]} = %s" for key in db_fields)
            track_db.execute(
                f"UPDATE Team SET {set_clause} WHERE TeamID = %s",
                list(db_fields.values()) + [team_id],
            )
        if members is not None:
            _sync_team_members(
                track_db,
                team_id,
                members,
                fields.get("captain_id", team["CaptainID"]),
                fields.get("formed_date") or str(team["FormedDate"]),
            )
        elif "captain_id" in fields:
            _update_captain_flags(track_db, team_id, fields["captain_id"])
    except Exception as exc:
        raise HTTPException(status_code=400, detail=humanize_db_error(exc)) from exc

    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "UPDATE",
        "Team",
        str(team_id),
        "SUCCESS",
        fields,
        ip,
    )
    return {"success": True, "message": "Team updated"}


@router.delete(
    "/{team_id}",
    description="**Access:** Admin or Coach.\n\n"
    "- **Admin** can delete any team.\n"
    "- **Coach** can only delete teams they manage (team.CoachID must match the current user).",
)
def delete_team(
    team_id: int,
    request: Request,
    current_user: dict = Depends(get_current_user),
    track_db=Depends(get_track_db),
    auth_db=Depends(get_auth_db),
):
    ip = request.client.host if request.client else "unknown"
    team = _get_team_or_404(track_db, team_id)
    if current_user["role"] not in ("Admin", "Coach"):
        raise HTTPException(status_code=403, detail="Access denied")
    if current_user["role"] == "Coach" and team["CoachID"] != current_user["member_id"]:
        raise HTTPException(status_code=403, detail="Coach can only delete their own teams")

    attach_debug_headers(request, fanout=shard_ids())
    for shard_id in shard_ids():
        with shard_cursor(shard_id) as (_, shard_db):
            shard_db.execute("DELETE FROM TeamMember WHERE TeamID = %s", (team_id,))
    track_db.execute("DELETE FROM Team WHERE TeamID = %s", (team_id,))
    write_audit_log(
        auth_db,
        current_user["user_id"],
        current_user["username"],
        "DELETE",
        "Team",
        str(team_id),
        "SUCCESS",
        None,
        ip,
    )
    return {"success": True, "message": f"Team {team_id} deleted"}
