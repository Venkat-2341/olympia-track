"""Central configuration for load tests."""

import os
from dotenv import load_dotenv

load_dotenv()


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    return int(value)


def _env_int_list(name: str, default: str) -> list[int]:
    raw_value = os.getenv(name, default)
    return [int(item.strip()) for item in raw_value.split(",") if item.strip()]


def _default_db_healthcheck(host: str, port: int, user: str, password: str) -> str:
    return (
        f"mysqladmin -h {host} -P {port} "
        f"-u {user} -p{password} ping"
    )

BASE_URL = os.getenv("TEST_BASE_URL", "http://localhost:8000")
TEST_API_PORT = _env_int("TEST_API_PORT", 8001)

# Credentials for each role (must exist in the database)
ADMIN_CREDS  = {"username": os.getenv("ADMIN_USERNAME",  "amit_admin"),   "password": os.getenv("ADMIN_PASSWORD",  "password123")}
COACH_CREDS  = {"username": os.getenv("COACH_USERNAME",  "sunita_coach"), "password": os.getenv("COACH_PASSWORD",  "password123")}
PLAYER_CREDS = {"username": os.getenv("PLAYER_USERNAME", "meera_player"), "password": os.getenv("PLAYER_PASSWORD", "password123")}

DB_HOST     = os.getenv("DB_HOST", "localhost")
DB_PORT     = _env_int("DB_PORT", 3306)
DB_USER     = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
TEAM_DB     = os.getenv("TEAM_DB", "").strip() or None

DB_AUTH  = os.getenv("AUTH_DB_NAME", TEAM_DB or "olympia_auth")
DB_TRACK = os.getenv("TRACK_META_DB", TEAM_DB or "olympia_track")
DB_TRACK_LEGACY = os.getenv("TRACK_LEGACY_DB", "olympia_track_legacy")
DB_TRACK_SHARDS = [
    db.strip()
    for db in os.getenv(
        "TRACK_SHARD_DBS",
        ",".join([TEAM_DB] * 3) if TEAM_DB else "olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2",
    ).split(",")
    if db.strip()
]
DB_SHARD_COUNT = _env_int("SHARD_COUNT", len(DB_TRACK_SHARDS) or 3)
SHARD_PORTS = _env_int_list(
    "SHARD_PORTS",
    ",".join(str(DB_PORT) for _ in range(DB_SHARD_COUNT)),
)
if len(SHARD_PORTS) != DB_SHARD_COUNT:
    raise RuntimeError("SHARD_PORTS must contain exactly SHARD_COUNT ports.")

# Pool / concurrency knobs
THREAD_COUNT     = 20
EQUIPMENT_QTY    = 5
REGISTRATION_DUP = 10
REQUEST_TIMEOUT  = _env_int("REQUEST_TIMEOUT", 15)
DB_POOL_SIZE     = _env_int("DB_POOL_SIZE", 32)
FAILURE_DB_POOL_SIZE = _env_int("FAILURE_DB_POOL_SIZE", 5)

TEST_DB_RESTART_CMD = os.getenv("TEST_DB_RESTART_CMD", "")
TEST_DB_HEALTHCHECK_CMD = os.getenv(
    "TEST_DB_HEALTHCHECK_CMD",
    _default_db_healthcheck(DB_HOST, DB_PORT, DB_USER, DB_PASSWORD),
)

LOCUST_USERS = _env_int("LOCUST_USERS", 100)
LOCUST_SPAWN_RATE = _env_int("LOCUST_SPAWN_RATE", 20)
LOCUST_DURATION = os.getenv("LOCUST_DURATION", "2m")
LOCUST_MAX_FAILURE_RATE = float(os.getenv("LOCUST_MAX_FAILURE_RATE", "5"))
LOCUST_MAX_P95_MS = float(os.getenv("LOCUST_MAX_P95_MS", "2000"))

# --- Multiple load profiles for ST-1 ---
LOAD_PROFILES = [
    {
        "name": "Medium",
        "users": 50,
        "spawn_rate": 10,
        "duration": "5m",
        "max_failure_rate": 5.0,
        "max_p95_ms": 2000.0,
    },
    {
        "name": "Heavy",
        "users": 200,
        "spawn_rate": 20,
        "duration": "5m",
        "max_failure_rate": 10.0,
        "max_p95_ms": 3000.0,
    },
    {
        "name": "Spike",
        "users": 500,
        "spawn_rate": 500,
        "duration": "2m",
        "max_failure_rate": 15.0,
        "max_p95_ms": 5000.0,
    },
]

# --- ST-2: Ramp-to-breaking-point config ---
STRESS_STEP_USERS = _env_int("STRESS_STEP_USERS", 50)
STRESS_MAX_USERS = _env_int("STRESS_MAX_USERS", 500)
STRESS_STEP_DURATION = os.getenv("STRESS_STEP_DURATION", "30s")
STRESS_FAILURE_THRESHOLD = float(os.getenv("STRESS_FAILURE_THRESHOLD", "20"))
STRESS_P95_THRESHOLD = float(os.getenv("STRESS_P95_THRESHOLD", "5000"))
