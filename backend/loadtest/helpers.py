"""Shared helpers: authenticated sessions, DB connections, test data factories."""

import random
import string
import threading
import requests
import mysql.connector
from requests.cookies import cookiejar_from_dict
from config import (
    BASE_URL, ADMIN_CREDS, COACH_CREDS, PLAYER_CREDS,
    DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_AUTH, DB_TRACK, DB_TRACK_SHARDS, SHARD_PORTS,
    DB_TRACK_LEGACY, REQUEST_TIMEOUT,
)

_AUTH_COOKIE_CACHE = {}
_AUTH_COOKIE_LOCK = threading.Lock()


# ── HTTP sessions ──────────────────────────────────────────────────────────

def login_session(creds: dict) -> requests.Session:
    """Return a fresh session preloaded with authenticated cookies."""
    cache_key = tuple(sorted(creds.items()))
    cached_cookies = _AUTH_COOKIE_CACHE.get(cache_key)

    if cached_cookies is None:
        with _AUTH_COOKIE_LOCK:
            cached_cookies = _AUTH_COOKIE_CACHE.get(cache_key)
            if cached_cookies is None:
                seed_session = requests.Session()
                r = seed_session.post(f"{BASE_URL}/auth/login", json=creds, timeout=REQUEST_TIMEOUT)
                r.raise_for_status()
                cached_cookies = requests.utils.dict_from_cookiejar(seed_session.cookies)
                _AUTH_COOKIE_CACHE[cache_key] = cached_cookies

    s = requests.Session()
    s.cookies = cookiejar_from_dict(cached_cookies)
    return s


def admin_session() -> requests.Session:
    return login_session(ADMIN_CREDS)


def coach_session() -> requests.Session:
    return login_session(COACH_CREDS)


def player_session() -> requests.Session:
    return login_session(PLAYER_CREDS)


def clear_session_cache() -> None:
    with _AUTH_COOKIE_LOCK:
        _AUTH_COOKIE_CACHE.clear()


# ── Database connections ───────────────────────────────────────────────────

def get_db(database: str = DB_TRACK, *, port: int | None = None):
    """Return (connection, cursor) pair for direct DB verification."""
    conn = mysql.connector.connect(
        host=DB_HOST, port=port or DB_PORT, user=DB_USER,
        password=DB_PASSWORD, database=database,
    )
    return conn, conn.cursor(dictionary=True)


def close_db(conn, cur):
    cur.close()
    conn.close()


def compute_shard_id(member_id: int) -> int:
    # Placement comes from the bucket map on the primary (it changes when the
    # cluster is rebalanced), not from a fixed modulo.
    return _bucket_owner()[member_id % len(_bucket_owner())]


_MAP_CACHE: dict = {"at": 0.0, "map": None}


def _bucket_owner() -> list[int]:
    import time

    if _MAP_CACHE["map"] is None or time.time() - _MAP_CACHE["at"] > 1.0:
        conn, cur = get_db(DB_TRACK)
        try:
            cur.execute("SELECT bucket_id, shard_id FROM shard_map ORDER BY bucket_id")
            _MAP_CACHE["map"] = [row["shard_id"] for row in cur.fetchall()]
            _MAP_CACHE["at"] = time.time()
        finally:
            close_db(conn, cur)
    return _MAP_CACHE["map"]


def shard_db_name(member_id: int | None = None, *, shard_id: int | None = None) -> str:
    if shard_id is None:
        if member_id is None:
            raise ValueError("member_id or shard_id is required")
        shard_id = compute_shard_id(member_id)
    return DB_TRACK_SHARDS[shard_id]


def shard_port(shard_id: int) -> int:
    return SHARD_PORTS[shard_id]


def get_shard_db(member_id: int | None = None, *, shard_id: int | None = None):
    if shard_id is None:
        if member_id is None:
            raise ValueError("member_id or shard_id is required")
        shard_id = compute_shard_id(member_id)
    return get_db(shard_db_name(member_id, shard_id=shard_id), port=shard_port(shard_id))


def iter_shard_ids():
    return sorted(set(_bucket_owner()))


def iter_shard_dbs():
    active = set(_bucket_owner())
    for shard_id, (db_name, port) in enumerate(zip(DB_TRACK_SHARDS, SHARD_PORTS)):
        if shard_id in active:
            yield shard_id, db_name, port


def fetch_member_row(member_id: int):
    conn, cur = get_shard_db(member_id)
    try:
        cur.execute("SELECT * FROM Member WHERE MemberID = %s", (member_id,))
        return cur.fetchone()
    finally:
        close_db(conn, cur)


def fetch_member_by_email(email: str):
    for shard_id, _, _ in iter_shard_dbs():
        conn, cur = get_shard_db(shard_id=shard_id)
        try:
            cur.execute("SELECT * FROM Member WHERE Email = %s", (email,))
            row = cur.fetchone()
            if row:
                row["_shard_id"] = shard_id
                return row
        finally:
            close_db(conn, cur)
    return None


def count_rows_across_shards(table: str, where_sql: str = "", params: tuple = ()) -> int:
    total = 0
    suffix = f" WHERE {where_sql}" if where_sql else ""
    for shard_id, _, _ in iter_shard_dbs():
        conn, cur = get_shard_db(shard_id=shard_id)
        try:
            cur.execute(f"SELECT COUNT(*) AS c FROM {table}{suffix}", params)
            total += int(cur.fetchone()["c"])
        finally:
            close_db(conn, cur)
    return total


def fetch_all_shard_rows(table: str, columns: str = "*", where_sql: str = "", params: tuple = ()):
    rows = []
    suffix = f" WHERE {where_sql}" if where_sql else ""
    for shard_id, _, _ in iter_shard_dbs():
        conn, cur = get_shard_db(shard_id=shard_id)
        try:
            cur.execute(f"SELECT {columns} FROM {table}{suffix}", params)
            shard_rows = cur.fetchall()
            for row in shard_rows:
                row["_shard_id"] = shard_id
            rows.extend(shard_rows)
        finally:
            close_db(conn, cur)
    return rows


def duplicate_ids_across_shards(table: str, id_column: str):
    counts = {}
    duplicates = []
    for row in fetch_all_shard_rows(table, columns=f"{id_column}, MemberID"):
        key = row[id_column]
        counts[key] = counts.get(key, 0) + 1
    for key, count in counts.items():
        if count > 1:
            duplicates.append({id_column: key, "cnt": count})
    return duplicates


def total_active_equipment_issued(equipment_id: int) -> int:
    total = 0
    for shard_id, _, _ in iter_shard_dbs():
        conn, cur = get_shard_db(shard_id=shard_id)
        try:
            cur.execute(
                """
                SELECT COALESCE(SUM(Quantity), 0) AS issued
                FROM EquipmentIssue
                WHERE EquipmentID = %s AND ReturnDate IS NULL
                """,
                (equipment_id,),
            )
            total += int(cur.fetchone()["issued"] or 0)
        finally:
            close_db(conn, cur)
    return total


def active_issue_row_count(equipment_id: int, member_id: int | None = None) -> int:
    total = 0
    for shard_id, _, _ in iter_shard_dbs():
        conn, cur = get_shard_db(shard_id=shard_id)
        try:
            if member_id is None:
                cur.execute(
                    "SELECT COUNT(*) AS cnt FROM EquipmentIssue WHERE EquipmentID = %s AND ReturnDate IS NULL",
                    (equipment_id,),
                )
            else:
                cur.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM EquipmentIssue
                    WHERE EquipmentID = %s AND MemberID = %s AND ReturnDate IS NULL
                    """,
                    (equipment_id, member_id),
                )
            total += int(cur.fetchone()["cnt"])
        finally:
            close_db(conn, cur)
    return total


def no_runtime_tables_in_meta():
    if len(set(DB_TRACK_SHARDS)) == 1 and DB_TRACK_SHARDS[0] == DB_TRACK and len(set(SHARD_PORTS)) > 1:
        # In the IITGN topology, shard 0 and the metadata DB intentionally share
        # the same database name on different MySQL instances.
        return []
    conn, cur = get_db(DB_TRACK)
    try:
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = %s
              AND table_name IN ('Member', 'TeamMember', 'PerformanceLog', 'MedicalRecord', 'EquipmentIssue')
            """,
                (DB_TRACK,),
        )
        return [next(iter(row.values())) for row in cur.fetchall()]
    finally:
        close_db(conn, cur)


# ── Data factories ─────────────────────────────────────────────────────────

def _rand(n=6):
    return "".join(random.choices(string.ascii_lowercase, k=n))


def create_test_equipment(session: requests.Session, total_qty: int = 5) -> int:
    """Create equipment via API and return its EquipmentID."""
    payload = {
        "equipment_name": f"TestEquip_{_rand()}",
        "total_quantity": total_qty,
        "equipment_condition": "New",
    }
    r = session.post(f"{BASE_URL}/api/equipment", json=payload, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.json()["data"]["equipment_id"]


def create_test_member_payload(role: str = "Player") -> dict:
    """Return a valid member-creation payload with unique fields."""
    tag = _rand(8)
    return {
        "name": f"Test User {tag}",
        "age": 25,
        "email": f"test_{tag}@example.com",
        "contact_number": f"+1{random.randint(1000000000,9999999999)}",
        "gender": "M",
        "role": role,
        "join_date": "2025-01-01",
        "username": f"user_{tag}",
        "password": "Test1234!",
    }


def create_test_tournament(session: requests.Session) -> int:
    """Create a tournament via API and return its TournamentID."""
    payload = {
        "tournament_name": f"TestTourney_{_rand()}",
        "start_date": "2025-06-01",
        "end_date": "2025-06-10",
        "status": "Upcoming",
    }
    r = session.post(f"{BASE_URL}/api/tournaments", json=payload, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.json()["data"]["tournament_id"]


def create_test_team(session: requests.Session, coach_member_id: int) -> int:
    """Create a team via API and return its TeamID."""
    payload = {
        "team_name": f"TestTeam_{_rand()}",
        "sport_id": 1,
        "formed_date": "2025-01-01",
        "coach_id": coach_member_id,
    }
    r = session.post(f"{BASE_URL}/api/teams", json=payload, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.json()["data"]["team_id"]


def add_member_to_team(
    session: requests.Session,
    team_id: int,
    member_id: int,
    *,
    position: str | None = None,
) -> None:
    """Add a member using the real team update API."""
    r = session.get(f"{BASE_URL}/api/teams/{team_id}", timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    roster = r.json()["data"]["roster"]
    members = []
    already_present = False
    for row in roster:
        existing_member_id = row["MemberID"]
        if existing_member_id == member_id:
            already_present = True
        members.append(
            {
                "member_id": existing_member_id,
                "position": row.get("Position"),
            }
        )
    if not already_present:
        members.append({"member_id": member_id, "position": position})
    update = session.put(
        f"{BASE_URL}/api/teams/{team_id}",
        json={"members": members},
        timeout=REQUEST_TIMEOUT,
    )
    update.raise_for_status()


def get_coach_member_id(session: requests.Session) -> int:
    """Get the member_id of the currently logged-in coach."""
    r = session.get(f"{BASE_URL}/auth/isAuth", timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.json()["data"]["member_id"]
