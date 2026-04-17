import os
from dotenv import load_dotenv

env_path = ".env.example"

load_dotenv()


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer.") from exc


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() == "true"


def _env_int_list(name: str, default: str) -> list[int]:
    raw_value = os.getenv(name, default)
    try:
        return [int(item.strip()) for item in raw_value.split(",") if item.strip()]
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a comma-separated list of integer ports.") from exc


DB_BASE_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": _env_int("DB_PORT", 3306),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", ""),
}

TEAM_DB_NAME = os.getenv("TEAM_DB", "").strip() or None
DEFAULT_TRACK_META_DB = TEAM_DB_NAME or "olympia_track"
DEFAULT_TRACK_SHARD_DBS = (
    ",".join([TEAM_DB_NAME] * 3)
    if TEAM_DB_NAME
    else "olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2"
)

AUTH_DB_NAME = os.getenv("AUTH_DB_NAME", TEAM_DB_NAME or "olympia_auth")
TRACK_META_DB = os.getenv("TRACK_META_DB", DEFAULT_TRACK_META_DB)
TRACK_LEGACY_DB = os.getenv("TRACK_LEGACY_DB", "olympia_track_legacy")

TRACK_SHARD_DBS = [
    database.strip()
    for database in os.getenv(
        "TRACK_SHARD_DBS",
        DEFAULT_TRACK_SHARD_DBS,
    ).split(",")
    if database.strip()
]

SHARD_COUNT = _env_int("SHARD_COUNT", len(TRACK_SHARD_DBS) or 3)
if len(TRACK_SHARD_DBS) != SHARD_COUNT:
    raise RuntimeError(
        "TRACK_SHARD_DBS must contain exactly SHARD_COUNT database names."
    )

SHARD_PORTS = _env_int_list(
    "SHARD_PORTS",
    ",".join(str(DB_BASE_CONFIG["port"]) for _ in range(SHARD_COUNT)),
)
if len(SHARD_PORTS) != SHARD_COUNT:
    raise RuntimeError("SHARD_PORTS must contain exactly SHARD_COUNT ports.")

SHARD_DEBUG = _env_bool("SHARD_DEBUG", False)


def _db_config(database_name: str, port: int | None = None) -> dict:
    config = {**DB_BASE_CONFIG, "database": database_name}
    if port is not None:
        config["port"] = port
    return config

DB_CONFIG_AUTH = {
    **DB_BASE_CONFIG,
    "database": AUTH_DB_NAME,
}

DB_CONFIG_TRACK = {
    **DB_BASE_CONFIG,
    "database": TRACK_META_DB,
}

DB_CONFIG_META = DB_CONFIG_TRACK
DB_CONFIG_SHARDS = [
    _db_config(database_name, port)
    for database_name, port in zip(TRACK_SHARD_DBS, SHARD_PORTS)
]

# Total potential pooled connections is roughly DB_POOL_SIZE * (2 + SHARD_COUNT).
# Keep this conservative by default so local MySQL max_connections is not exhausted.
DB_POOL_SIZE = _env_int("DB_POOL_SIZE", 8)
AUTH_DB_POOL_SIZE = _env_int("AUTH_DB_POOL_SIZE", min(DB_POOL_SIZE, 16))
META_DB_POOL_SIZE = _env_int("META_DB_POOL_SIZE", min(DB_POOL_SIZE, 16))
SHARD_DB_POOL_SIZE = _env_int("SHARD_DB_POOL_SIZE", min(DB_POOL_SIZE, 8))

JWT_SECRET       = os.getenv("JWT_SECRET", "change-me")

JWT_EXPIRY_HOURS = _env_int("JWT_EXPIRY_HOURS", 8)

ALGORITHM        = "HS256"

SECURE_COOKIES   = _env_bool("SECURE_COOKIES", False)

ACCESS_TOKEN_EXPIRY_MINUTES = _env_int("ACCESS_TOKEN_EXPIRY_MINUTES", 15)
