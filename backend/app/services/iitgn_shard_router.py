from __future__ import annotations

import os
from dataclasses import dataclass

import mysql.connector


HOST = os.getenv("DB_HOST", "10.0.116.184")
USER = os.getenv("DB_USER", "Stava")
PASSWORD = os.getenv("DB_PASSWORD", "")
DATABASE = os.getenv("TEAM_DB") or os.getenv("TRACK_META_DB", "Stava")
SHARD_COUNT = int(os.getenv("SHARD_COUNT", "3"))


def _env_ports() -> list[int]:
    raw_ports = os.getenv("SHARD_PORTS", "3307,3308,3309")
    ports = [int(port.strip()) for port in raw_ports.split(",") if port.strip()]
    if len(ports) != SHARD_COUNT:
        raise RuntimeError("SHARD_PORTS must contain exactly SHARD_COUNT ports.")
    return ports


@dataclass(frozen=True)
class Shard:
    shard_id: int
    port: int


SHARDS = tuple(Shard(shard_id=idx, port=port) for idx, port in enumerate(_env_ports()))


def compute_shard_id(member_id: int) -> int:
    return member_id % SHARD_COUNT


def shard_for_member(member_id: int) -> Shard:
    return SHARDS[compute_shard_id(member_id)]


def connect(shard: Shard):
    return mysql.connector.connect(
        host=HOST,
        port=shard.port,
        user=USER,
        password=PASSWORD,
        database=DATABASE,
    )


def _delete_member_from_shard(shard: Shard, member_id: int) -> None:
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("DELETE FROM Member WHERE MemberID = %s", (member_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def insert_member(member: dict) -> dict:
    shard = shard_for_member(member["member_id"])
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    inserted_member = False
    try:
        cursor.execute(
            """
            INSERT INTO Member
                (MemberID, Name, Image, Age, Email, ContactNumber, Gender, Role, JoinDate)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                member["member_id"],
                member["name"],
                member.get("image"),
                member["age"],
                member["email"],
                member["contact_number"],
                member["gender"],
                member["role"],
                member["join_date"],
            ),
        )
        conn.commit()
        inserted_member = True
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()

    try:
        sync_member_directory(member, shard.shard_id)
    except Exception:
        if inserted_member:
            _delete_member_from_shard(shard, member["member_id"])
        raise
    return {"shard_id": shard.shard_id, "port": shard.port}


def sync_member_directory(member: dict, shard_id: int) -> None:
    directory_shard = SHARDS[0]
    conn = connect(directory_shard)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT member_id FROM member_directory WHERE member_id = %s", (member["member_id"],))
        existing = cursor.fetchone()
        if existing:
            cursor.execute(
                """
                UPDATE member_directory
                SET shard_id = %s,
                    name = %s,
                    role = %s,
                    email = %s
                WHERE member_id = %s
                """,
                (shard_id, member["name"], member["role"], member["email"], member["member_id"]),
            )
        else:
            cursor.execute(
                """
                INSERT INTO member_directory (member_id, shard_id, name, role, email)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (member["member_id"], shard_id, member["name"], member["role"], member["email"]),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def lookup_member(member_id: int) -> dict:
    shard = shard_for_member(member_id)
    rows = query_members_on_shard(shard, "MemberID = %s", (member_id,))
    return {"routing": {"shard_id": shard.shard_id, "port": shard.port}, "rows": rows}


def range_members(start_id: int, end_id: int) -> dict:
    merged_rows: list[dict] = []
    summaries = []
    for shard in SHARDS:
        rows = query_members_on_shard(shard, "MemberID BETWEEN %s AND %s", (start_id, end_id))
        summaries.append({"shard_id": shard.shard_id, "port": shard.port, "count": len(rows)})
        merged_rows.extend(rows)
    merged_rows.sort(key=lambda row: row["MemberID"])
    return {"summaries": summaries, "rows": merged_rows}


def verify_members() -> dict:
    rows = range_members(-2147483648, 2147483647)["rows"]
    placement_errors = []
    duplicates = []
    seen: dict[int, int] = {}
    for row in rows:
        member_id = row["MemberID"]
        expected = compute_shard_id(member_id)
        actual = row["shard_id"]
        if actual != expected:
            placement_errors.append({"member_id": member_id, "actual": actual, "expected": expected})
        if member_id in seen:
            duplicates.append({"member_id": member_id, "first": seen[member_id], "duplicate": actual})
        seen[member_id] = actual
    return {
        "total_rows": len(rows),
        "unique_member_ids": len(seen),
        "placement_errors": placement_errors,
        "duplicates": duplicates,
    }


def query_members_on_shard(shard: Shard, where_sql: str, params: tuple) -> list[dict]:
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            f"""
            SELECT MemberID, Name, Age, Email, ContactNumber, Gender, Role, JoinDate
            FROM Member
            WHERE {where_sql}
            ORDER BY MemberID
            """,
            params,
        )
        rows = cursor.fetchall()
        for row in rows:
            row["shard_id"] = shard.shard_id
            row["port"] = shard.port
            row["expected_shard"] = compute_shard_id(row["MemberID"])
            row["JoinDate"] = str(row["JoinDate"])
        return rows
    finally:
        cursor.close()
        conn.close()
