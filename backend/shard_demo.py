from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv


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


def query_members(shard: Shard, where_sql: str = "1 = 1", params: tuple = ()) -> list[dict]:
    conn = connect(shard)
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            f"""
            SELECT MemberID, Name, MOD(MemberID, %s) AS expected_shard
            FROM Member
            WHERE {where_sql}
            ORDER BY MemberID
            """,
            (SHARD_COUNT, *params),
        )
        rows = cursor.fetchall()
        for row in rows:
            row["queried_shard"] = shard.shard_id
            row["mysql_port"] = shard.port
        return rows
    finally:
        cursor.close()
        conn.close()


def lookup_member(member_id: int) -> None:
    shard_id = compute_shard_id(member_id)
    shard = SHARDS[shard_id]
    print(f"Lookup request: MemberID = {member_id}")
    print(f"Router calculation: {member_id} % {SHARD_COUNT} = {shard_id}")
    print(f"Routing to shard {shard.shard_id} on port {shard.port}\n")

    rows = query_members(shard, "MemberID = %s", (member_id,))
    if not rows:
        print("No row found on the routed shard.")
        return
    print_row(rows[0])


def range_members(start_id: int, end_id: int) -> None:
    print(f"Range request: MemberID BETWEEN {start_id} AND {end_id}")
    print("Router action: fan out to all shards, then merge and sort.\n")

    merged_rows: list[dict] = []
    for shard in SHARDS:
        rows = query_members(shard, "MemberID BETWEEN %s AND %s", (start_id, end_id))
        print(f"Shard {shard.shard_id} on port {shard.port} returned {len(rows)} row(s).")
        for row in rows:
            print(f"  MemberID={row['MemberID']}, Name={row['Name']}")
        merged_rows.extend(rows)

    merged_rows.sort(key=lambda row: row["MemberID"])
    print("\nMerged result returned by router:")
    if not merged_rows:
        print("  No rows found.")
        return
    for row in merged_rows:
        print_row(row)


def verify_shards() -> None:
    print("Verifying placement, duplicate MemberID values, and row counts.\n")
    seen: dict[int, int] = {}
    total = 0
    placement_errors = []
    duplicate_errors = []

    for shard in SHARDS:
        rows = query_members(shard)
        total += len(rows)
        print(f"Shard {shard.shard_id} on port {shard.port}: {len(rows)} Member row(s)")
        for row in rows:
            member_id = row["MemberID"]
            expected_shard = compute_shard_id(member_id)
            if expected_shard != shard.shard_id:
                placement_errors.append((member_id, shard.shard_id, expected_shard))
            if member_id in seen:
                duplicate_errors.append((member_id, seen[member_id], shard.shard_id))
            seen[member_id] = shard.shard_id

    print(f"\nTotal Member rows across shards: {total}")
    print(f"Unique MemberID values across shards: {len(seen)}")

    if placement_errors:
        print("\nPlacement errors:")
        for member_id, actual, expected in placement_errors:
            print(f"  MemberID {member_id}: found on shard {actual}, expected shard {expected}")
    else:
        print("Placement check: PASS")

    if duplicate_errors:
        print("\nDuplicate errors:")
        for member_id, first_shard, duplicate_shard in duplicate_errors:
            print(f"  MemberID {member_id}: found on shard {first_shard} and shard {duplicate_shard}")
    else:
        print("Duplicate check: PASS")


def print_row(row: dict) -> None:
    print(
        "  "
        f"MemberID={row['MemberID']}, "
        f"Name={row['Name']}, "
        f"Shard={row['queried_shard']}, "
        f"Port={row['mysql_port']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Stava sharding demo router.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    lookup_parser = subparsers.add_parser("lookup", help="Route one MemberID lookup to exactly one shard.")
    lookup_parser.add_argument("member_id", type=int)

    range_parser = subparsers.add_parser("range", help="Fan out a MemberID range query to all shards.")
    range_parser.add_argument("start_id", type=int)
    range_parser.add_argument("end_id", type=int)

    subparsers.add_parser("verify", help="Verify correct placement and no duplicate MemberID values.")

    args = parser.parse_args()
    if args.command == "lookup":
        lookup_member(args.member_id)
    elif args.command == "range":
        if args.start_id > args.end_id:
            raise SystemExit("start_id must be less than or equal to end_id.")
        range_members(args.start_id, args.end_id)
    elif args.command == "verify":
        verify_shards()


if __name__ == "__main__":
    main()
