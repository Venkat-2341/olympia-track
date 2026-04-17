from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import mysql.connector
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel


load_dotenv(Path(__file__).resolve().parent / ".env")

HOST = os.getenv("DB_HOST", "10.0.116.184")
USER = os.getenv("DB_USER", "Stava")
PASSWORD = os.getenv("DB_PASSWORD", "")
DATABASE = os.getenv("TEAM_DB") or os.getenv("TRACK_META_DB", "Stava")
SHARD_COUNT = int(os.getenv("SHARD_COUNT", "3"))


def _env_ports() -> list[int]:
    raw_ports = os.getenv("SHARD_PORTS", "3307,3308,3309")
    try:
        ports = [int(port.strip()) for port in raw_ports.split(",") if port.strip()]
    except ValueError as exc:
        raise RuntimeError("SHARD_PORTS must be a comma-separated list of integer ports.") from exc
    if len(ports) != SHARD_COUNT:
        raise RuntimeError("SHARD_PORTS must contain exactly SHARD_COUNT ports.")
    return ports


@dataclass(frozen=True)
class Shard:
    shard_id: int
    port: int


SHARDS = tuple(Shard(shard_id=idx, port=port) for idx, port in enumerate(_env_ports()))


class MemberCreate(BaseModel):
    member_id: int
    name: str
    age: int
    email: str
    contact_number: str
    gender: str
    role: str = "Player"
    join_date: str
    image: Optional[str] = None


app = FastAPI(
    title="Stava Shard Routing Demo",
    description="Minimal API that routes Member inserts/lookups/range queries across the three IITGN shards.",
)


def compute_shard_id(member_id: int) -> int:
    return member_id % SHARD_COUNT


def connect(shard: Shard):
    return mysql.connector.connect(
        host=HOST,
        port=shard.port,
        user=USER,
        password=PASSWORD,
        database=DATABASE,
    )


def fetch_one(shard: Shard, sql: str, params: tuple) -> dict | None:
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(sql, params)
        return cursor.fetchone()
    finally:
        cursor.close()
        conn.close()


def sync_member_directory(body: MemberCreate, shard_id: int) -> None:
    directory_shard = SHARDS[0]
    directory_conn = connect(directory_shard)
    directory_cursor = directory_conn.cursor(dictionary=True)
    try:
        directory_cursor.execute("SELECT member_id FROM member_directory WHERE member_id = %s", (body.member_id,))
        existing = directory_cursor.fetchone()
        if existing:
            directory_cursor.execute(
                """
                UPDATE member_directory
                SET shard_id = %s,
                    name = %s,
                    role = %s,
                    email = %s
                WHERE member_id = %s
                """,
                (shard_id, body.name, body.role, body.email, body.member_id),
            )
        else:
            directory_cursor.execute(
                """
                INSERT INTO member_directory (member_id, shard_id, name, role, email)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (body.member_id, shard_id, body.name, body.role, body.email),
            )
        directory_conn.commit()
    except Exception:
        directory_conn.rollback()
        raise
    finally:
        directory_cursor.close()
        directory_conn.close()


def delete_member_from_shard(shard: Shard, member_id: int) -> None:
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


@app.get("/health")
def health():
    statuses = []
    for shard in SHARDS:
        try:
            conn = connect(shard)
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT @@hostname AS hostname, DATABASE() AS db")
            row = cursor.fetchone()
            statuses.append(
                {
                    "shard_id": shard.shard_id,
                    "port": shard.port,
                    "status": "ok",
                    "hostname": row["hostname"],
                    "database": row["db"],
                }
            )
            cursor.close()
            conn.close()
        except Exception as exc:
            statuses.append({"shard_id": shard.shard_id, "port": shard.port, "status": "error", "error": str(exc)})
    return {"success": True, "shards": statuses}


@app.post("/members")
def create_member(body: MemberCreate):
    shard_id = compute_shard_id(body.member_id)
    shard = SHARDS[shard_id]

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
                body.member_id,
                body.name,
                body.image,
                body.age,
                body.email,
                body.contact_number,
                body.gender,
                body.role,
                body.join_date,
            ),
        )
        conn.commit()
        inserted_member = True
    except Exception as exc:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        cursor.close()
        conn.close()

    try:
        sync_member_directory(body, shard_id)
    except Exception as exc:
        if inserted_member:
            delete_member_from_shard(shard, body.member_id)
        raise HTTPException(
            status_code=400,
            detail=f"Directory sync failed; shard insert was rolled back: {exc}",
        ) from exc

    return {
        "success": True,
        "message": "Member inserted through application router",
        "routing": {
            "shard_key": "MemberID",
            "rule": f"{body.member_id} % {SHARD_COUNT}",
            "target_shard": shard_id,
            "target_port": shard.port,
        },
        "data": body.model_dump(),
    }


@app.get("/members/{member_id}")
def get_member(member_id: int):
    shard_id = compute_shard_id(member_id)
    shard = SHARDS[shard_id]
    row = fetch_one(
        shard,
        """
        SELECT MemberID, Name, Age, Email, ContactNumber, Gender, Role, JoinDate
        FROM Member
        WHERE MemberID = %s
        """,
        (member_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Member not found on routed shard")
    return {
        "success": True,
        "routing": {
            "shard_key": "MemberID",
            "rule": f"{member_id} % {SHARD_COUNT}",
            "target_shard": shard_id,
            "target_port": shard.port,
        },
        "data": row,
    }


@app.get("/members")
def range_members(start_id: int, end_id: int):
    if start_id > end_id:
        raise HTTPException(status_code=400, detail="start_id must be <= end_id")

    merged_rows = []
    shard_summaries = []
    for shard in SHARDS:
        conn = connect(shard)
        cursor = conn.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT MemberID, Name, Age, Email
                FROM Member
                WHERE MemberID BETWEEN %s AND %s
                ORDER BY MemberID
                """,
                (start_id, end_id),
            )
            rows = cursor.fetchall()
            shard_summaries.append({"shard_id": shard.shard_id, "port": shard.port, "rows": len(rows)})
            for row in rows:
                row["shard_id"] = shard.shard_id
                row["port"] = shard.port
            merged_rows.extend(rows)
        finally:
            cursor.close()
            conn.close()

    merged_rows.sort(key=lambda row: row["MemberID"])
    return {
        "success": True,
        "routing": {
            "query_type": "range",
            "strategy": "fan-out to all shards and merge",
            "shards_queried": shard_summaries,
        },
        "data": merged_rows,
    }
