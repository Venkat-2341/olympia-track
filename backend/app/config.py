"""Runtime configuration.

Topology model
--------------
* One **primary** MySQL server hosts the auth DB (users, sessions, audit log)
  and the metadata DB (global tables, locators, directory, shard map, sagas).
* N **shard nodes** each host one shard database with the member-owned
  tables. A shard node may have a read **replica**.
* Members are hashed into ``VIRTUAL_BUCKETS`` fixed buckets
  (``bucket = MemberID % VIRTUAL_BUCKETS``). The ``shard_map`` table on the
  primary maps every bucket to a shard node, so adding a node only moves the
  buckets that are reassigned instead of rehashing every row.

Every setting can be overridden through environment variables (see
``.env.example``). The defaults match ``docker compose up``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer.") from exc


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number.") from exc


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: str = "") -> list[str]:
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _stretch(values: list[str], count: int, fallback: str, name: str) -> list[str]:
    """Allow a single value to be broadcast to every shard node."""
    if not values:
        return [fallback] * count
    if len(values) == 1 and count > 1:
        return values * count
    if len(values) != count:
        raise RuntimeError(f"{name} must contain 1 or {count} comma-separated values.")
    return values


# --------------------------------------------------------------------------
# Primary (auth + metadata)
# --------------------------------------------------------------------------
DB_BASE_CONFIG = {
    "host": os.getenv("DB_HOST", "127.0.0.1"),
    "port": _env_int("DB_PORT", 3310),
    "user": os.getenv("DB_USER", "olympia_app"),
    "password": os.getenv("DB_PASSWORD", "olympia_app_pw"),
    "connection_timeout": _env_int("DB_CONNECT_TIMEOUT", 3),
}

AUTH_DB_NAME = os.getenv("AUTH_DB_NAME", "olympia_auth")
TRACK_META_DB = os.getenv("TRACK_META_DB", "olympia_track")
TRACK_LEGACY_DB = os.getenv("TRACK_LEGACY_DB", "olympia_track_legacy")

DB_CONFIG_AUTH = {**DB_BASE_CONFIG, "database": AUTH_DB_NAME}
DB_CONFIG_TRACK = {**DB_BASE_CONFIG, "database": TRACK_META_DB}
DB_CONFIG_META = DB_CONFIG_TRACK


# --------------------------------------------------------------------------
# Shard nodes
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class NodeConfig:
    host: str
    port: int
    database: str

    def as_connect_kwargs(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "user": DB_BASE_CONFIG["user"],
            "password": DB_BASE_CONFIG["password"],
            "connection_timeout": DB_BASE_CONFIG["connection_timeout"],
        }

    @property
    def label(self) -> str:
        return f"{self.host}:{self.port}/{self.database}"


@dataclass(frozen=True)
class ShardNode:
    shard_id: int
    primary: NodeConfig
    replica: Optional[NodeConfig]


_shard_ports = [int(p) for p in _env_list("SHARD_PORTS", "3307,3308,3309,3311")]
SHARD_COUNT = _env_int("SHARD_COUNT", len(_shard_ports))
if len(_shard_ports) != SHARD_COUNT:
    raise RuntimeError("SHARD_PORTS must contain exactly SHARD_COUNT ports.")

TRACK_SHARD_DBS = _stretch(_env_list("TRACK_SHARD_DBS"), SHARD_COUNT, "olympia_shard", "TRACK_SHARD_DBS")
SHARD_HOSTS = _stretch(_env_list("SHARD_HOSTS"), SHARD_COUNT, DB_BASE_CONFIG["host"], "SHARD_HOSTS")
SHARD_PORTS = _shard_ports

# Replicas are optional. Use "-" (or leave empty) for a shard without a replica.
_replica_ports_raw = _env_list("SHARD_REPLICA_PORTS", "3317,3318,3319,-")
_replica_ports_raw = _stretch(_replica_ports_raw, SHARD_COUNT, "-", "SHARD_REPLICA_PORTS")
_replica_hosts = _stretch(_env_list("SHARD_REPLICA_HOSTS"), SHARD_COUNT, DB_BASE_CONFIG["host"], "SHARD_REPLICA_HOSTS")

SHARD_NODES: list[ShardNode] = []
for _idx in range(SHARD_COUNT):
    _primary = NodeConfig(SHARD_HOSTS[_idx], SHARD_PORTS[_idx], TRACK_SHARD_DBS[_idx])
    _replica_port = _replica_ports_raw[_idx]
    _replica = None
    if _replica_port not in {"-", "", "none"}:
        _replica = NodeConfig(_replica_hosts[_idx], int(_replica_port), TRACK_SHARD_DBS[_idx])
    SHARD_NODES.append(ShardNode(_idx, _primary, _replica))

# Backwards-compatible view used by older scripts.
DB_CONFIG_SHARDS = [node.primary.as_connect_kwargs() for node in SHARD_NODES]

# Shards that own buckets when the cluster is bootstrapped. Extra configured
# nodes start empty and receive buckets through the online rebalancer.
INITIAL_ACTIVE_SHARDS = [int(s) for s in _env_list("INITIAL_ACTIVE_SHARDS", "0,1,2")]

# Fixed virtual-bucket count. 48 is divisible by 2, 3, 4, 6, 8, 12 and 16, so
# the initial layout (bucket % 3) is identical to the old MemberID % 3 scheme
# and the keyspace splits evenly for most cluster sizes.
VIRTUAL_BUCKETS = _env_int("VIRTUAL_BUCKETS", 48)

# --------------------------------------------------------------------------
# Routing / resilience knobs
# --------------------------------------------------------------------------
SHARD_DEBUG = _env_bool("SHARD_DEBUG", True)
SHARD_MAP_TTL_SECONDS = _env_float("SHARD_MAP_TTL_SECONDS", 1.0)
BUCKET_LOCK_WAIT_SECONDS = _env_int("BUCKET_LOCK_WAIT_SECONDS", 5)
REBALANCE_SOURCE_GRACE_SECONDS = _env_float("REBALANCE_SOURCE_GRACE_SECONDS", 2.0)
READ_FROM_REPLICAS = _env_bool("READ_FROM_REPLICAS", True)
MAX_REPLICA_LAG_SECONDS = _env_int("MAX_REPLICA_LAG_SECONDS", 2)
FANOUT_WORKERS = _env_int("FANOUT_WORKERS", 16)
CIRCUIT_FAILURE_THRESHOLD = _env_int("CIRCUIT_FAILURE_THRESHOLD", 3)
CIRCUIT_RESET_SECONDS = _env_float("CIRCUIT_RESET_SECONDS", 5.0)
HEALTH_CHECK_INTERVAL_SECONDS = _env_float("HEALTH_CHECK_INTERVAL_SECONDS", 2.0)
SAGA_RECOVERY_AFTER_SECONDS = _env_int("SAGA_RECOVERY_AFTER_SECONDS", 30)
POOL_ACQUIRE_TIMEOUT_SECONDS = _env_float("POOL_ACQUIRE_TIMEOUT_SECONDS", 5.0)

# --------------------------------------------------------------------------
# Pools. Sized above (request concurrency x nesting depth): a request can
# hold an auth + a metadata connection and take one or two short nested ones.
# FastAPI's threadpool runs at most 40 sync handlers at once.
# --------------------------------------------------------------------------
DB_POOL_SIZE = _env_int("DB_POOL_SIZE", 64)
AUTH_DB_POOL_SIZE = _env_int("AUTH_DB_POOL_SIZE", DB_POOL_SIZE * 2)
META_DB_POOL_SIZE = _env_int("META_DB_POOL_SIZE", DB_POOL_SIZE * 2)
SHARD_DB_POOL_SIZE = _env_int("SHARD_DB_POOL_SIZE", DB_POOL_SIZE)

# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------
JWT_SECRET = os.getenv("JWT_SECRET", "dev-only-change-me-please-32-chars!!")
JWT_EXPIRY_HOURS = _env_int("JWT_EXPIRY_HOURS", 8)
ALGORITHM = "HS256"
SECURE_COOKIES = _env_bool("SECURE_COOKIES", False)
ACCESS_TOKEN_EXPIRY_MINUTES = _env_int("ACCESS_TOKEN_EXPIRY_MINUTES", 15)
