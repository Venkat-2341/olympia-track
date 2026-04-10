from __future__ import annotations

import os
from contextlib import contextmanager

import mysql.connector
import mysql.connector.pooling

from app.config import (
    DB_CONFIG_AUTH,
    DB_CONFIG_META,
    DB_CONFIG_SHARDS,
    DB_POOL_SIZE,
    TRACK_SHARD_DBS,
)

_api_secret = os.getenv("API_CONTEXT_SECRET")
if not _api_secret:
    raise RuntimeError(
        "API_CONTEXT_SECRET is required so database tamper-detection triggers can recognize API writes."
    )

_auth_pool = mysql.connector.pooling.MySQLConnectionPool(
    pool_name="olympia_auth_pool",
    pool_size=DB_POOL_SIZE,
    **DB_CONFIG_AUTH,
)

_meta_pool = mysql.connector.pooling.MySQLConnectionPool(
    pool_name="olympia_track_meta_pool",
    pool_size=DB_POOL_SIZE,
    **DB_CONFIG_META,
)

_track_pool = _meta_pool

_shard_pools = {
    shard_id: mysql.connector.pooling.MySQLConnectionPool(
        pool_name=f"olympia_track_shard_{shard_id}_pool",
        pool_size=DB_POOL_SIZE,
        **config,
    )
    for shard_id, config in enumerate(DB_CONFIG_SHARDS)
}


def apply_api_context(cursor) -> None:
    if _api_secret:
        cursor.execute("SET @api_context = %s", (_api_secret,))


def _open_cursor(conn):
    cursor = conn.cursor(dictionary=True)
    apply_api_context(cursor)
    return cursor


def _yield_cursor(conn):
    cursor = _open_cursor(conn)
    try:
        yield cursor
        if cursor.with_rows:
            cursor.fetchall()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def _get_cursor(pool):
    conn = pool.get_connection()
    yield from _yield_cursor(conn)


def get_auth_db():
    """FastAPI dependency that yields a cursor into olympia_auth."""
    yield from _get_cursor(_auth_pool)


def get_track_db():
    """FastAPI dependency that yields a cursor into the global metadata DB."""
    yield from _get_cursor(_meta_pool)


def get_meta_db():
    """Alias for the global metadata DB dependency."""
    yield from _get_cursor(_meta_pool)


def get_cross_db():
    """Single-connection cursor for auth + metadata + shard writes on one MySQL server.

    Default DB: olympia_auth, so auth tables can remain unqualified.
    Metadata/shard tables should be referenced with fully qualified names.
    """
    conn = mysql.connector.connect(**DB_CONFIG_AUTH)
    yield from _yield_cursor(conn)


def get_shard_pool(shard_id: int):
    try:
        return _shard_pools[shard_id]
    except KeyError as exc:
        raise ValueError(f"Unknown shard_id {shard_id}") from exc


def get_shard_db_name(shard_id: int) -> str:
    try:
        return TRACK_SHARD_DBS[shard_id]
    except IndexError as exc:
        raise ValueError(f"Unknown shard_id {shard_id}") from exc


@contextmanager
def shard_cursor(shard_id: int):
    conn = get_shard_pool(shard_id).get_connection()
    cursor = _open_cursor(conn)
    try:
        yield conn, cursor
        if cursor.with_rows:
            cursor.fetchall()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


@contextmanager
def meta_cursor():
    conn = _meta_pool.get_connection()
    cursor = _open_cursor(conn)
    try:
        yield conn, cursor
        if cursor.with_rows:
            cursor.fetchall()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def ping_database(pool) -> None:
    conn = pool.get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT 1")
        cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


def ping_track_topology() -> dict[str, str]:
    statuses = {DB_CONFIG_META["database"]: "ok"}
    ping_database(_meta_pool)
    for shard_id, pool in _shard_pools.items():
        ping_database(pool)
        statuses[get_shard_db_name(shard_id)] = "ok"
    return statuses
