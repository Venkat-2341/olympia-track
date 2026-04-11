from fastapi import HTTPException

from app.services.sharding import coach_manages_member


def assert_coach_manages_member(
    _track_db,
    current_user: dict,
    member_id: int,
    detail: str = "Coach can only access players on their teams.",
) -> None:
    """Raises 403 if current_user is a Coach not managing member_id. No-op otherwise."""
    if current_user["role"] != "Coach":
        return
    if not coach_manages_member(current_user["member_id"], member_id):
        raise HTTPException(status_code=403, detail=detail)
