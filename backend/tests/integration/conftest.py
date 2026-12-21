"""Integration tests: run against a live cluster (``docker compose up``).

    cd backend && pytest tests/integration -v

Environment (defaults match docker-compose.yml host ports):
    API_URL               http://127.0.0.1:8000
    MYSQL_ROOT_PASSWORD   rootpw
    PRIMARY_PORT          3310
    SHARD_HOST_PORTS      3307,3308,3309,3311
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid

import httpx
import mysql.connector
import pytest

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000")
ROOT_PW = os.getenv("MYSQL_ROOT_PASSWORD", "rootpw")
HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
PRIMARY_PORT = int(os.getenv("PRIMARY_PORT", "3310"))
SHARD_PORTS = [int(p) for p in os.getenv("SHARD_HOST_PORTS", "3307,3308,3309,3311").split(",")]
SHARD_DB = os.getenv("SHARD_DB", "olympia_shard")

CREDS = {
    "admin": ("vikram_admin", "admin123"),
    "coach": ("raj_coach", "coach123"),
    "player": ("aarav_player", "player123"),
}


def login(role: str) -> httpx.Client:
    client = httpx.Client(base_url=API_URL, timeout=60)
    username, password = CREDS[role]
    response = client.post("/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return client


@pytest.fixture(scope="session", autouse=True)
def wait_for_api():
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            if httpx.get(f"{API_URL}/health/live", timeout=3).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(2)
    pytest.exit(f"API at {API_URL} is not reachable")


@pytest.fixture(scope="session")
def admin() -> httpx.Client:
    return login("admin")


@pytest.fixture(scope="session")
def coach() -> httpx.Client:
    return login("coach")


@pytest.fixture(scope="session")
def player() -> httpx.Client:
    return login("player")


def root_conn(port: int, database: str | None = None):
    return mysql.connector.connect(host=HOST, port=port, user="root", password=ROOT_PW, database=database, autocommit=True)


def shard_query(shard_id: int, sql: str, params: tuple = ()) -> list[dict]:
    conn = root_conn(SHARD_PORTS[shard_id], SHARD_DB)
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(sql, params)
        return cur.fetchall()
    finally:
        conn.close()


def primary_query(sql: str, params: tuple = ()) -> list[dict]:
    conn = root_conn(PRIMARY_PORT)
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(sql, params)
        return cur.fetchall() if cur.with_rows else []
    finally:
        conn.close()


def unique(prefix: str = "t") -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def new_member_payload(role: str = "Player") -> dict:
    tag = unique()
    return {
        "name": "Test " + "".join(chr(ord("a") + int(c, 16) % 26) for c in tag[1:]).title(),
        "age": 21,
        "email": f"{tag}@itest.local",
        "contact_number": "9" + str(abs(hash(tag)))[:9].rjust(9, "1"),
        "gender": "F",
        "role": role,
        "join_date": "2024-06-01",
        "username": f"u_{tag}",
        "password": "Passw0rd!",
    }


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "ps"], capture_output=True, timeout=10).returncode == 0
    except Exception:
        return False


def retrying(fn, attempts: int = 30, delay: float = 0.5):
    """Retry on 503 (bucket being moved / node unavailable): what a real client does."""
    for _ in range(attempts):
        response = fn()
        if response.status_code != 503:
            return response
        time.sleep(delay)
    return response
