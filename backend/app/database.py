"""Connection management for the primary and every shard node.

* One pool per node, created lazily, so a node that is down at startup does
  not stop the API from booting.
* Every node sits behind a circuit breaker (see ``services/resilience.py``).
* ``shard_cursor`` always talks to a shard's primary (writes, consistent
  reads). ``shard_read_cursor`` prefers the shard's replica when it is
  healthy and caught up, and falls back to the replica when the primary is
  down (degraded, read-only mode).
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import asynccontextmanager, contextmanager

import queue

import anyio
import mysql.connector
from mysql.connector import errors as mysql_errors

from app.config import (
    AUTH_DB_POOL_SIZE,
    DB_CONFIG_AUTH,
    DB_CONFIG_META,
    MAX_REPLICA_LAG_SECONDS,
    META_DB_POOL_SIZE,
    POOL_ACQUIRE_TIMEOUT_SECONDS,
    READ_FROM_REPLICAS,
    SHARD_DB_POOL_SIZE,
    SHARD_NODES,
    TRACK_SHARD_DBS,
)
from app.services.resilience import REGISTRY, NodeUnavailable

_api_secret = os.getenv("API_CONTEXT_SECRET")
if not _api_secret:
    raise RuntimeError(
        "API_CONTEXT_SECRET is required so database tamper-detection triggers can recognize API writes."
    )

PRIMARY_NODE = "primary"

# errno values that mean "the node is unreachable / the connection died".
_CONNECTIVITY_ERRNOS = {2002, 2003, 2005, 2006, 2013, 2055, 1040, 1053, 1290}

class PoolExhausted(RuntimeError):
    pass


class _PooledConnection:
    """Proxy whose ``close()`` returns the connection to its pool.

    Call ``mark_dirty()`` after changing a session variable; only dirty
    connections pay for a session reset when they go back to the pool.
    """

    __slots__ = ("_pool", "_conn", "_closed")

    def __init__(self, pool: "NodePool", conn):
        self._pool, self._conn, self._closed = pool, conn, False

    def mark_dirty(self) -> None:
        self._conn._olympia_dirty = True

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._pool.release(self._conn)

    def __getattr__(self, name):
        return getattr(self._conn, name)


class NodePool:
    """Blocking, lazily-grown connection pool for one MySQL node.

    Used instead of ``mysql.connector.pooling``, which (a) is capped at 32
    connections, (b) raises immediately when empty instead of waiting and
    (c) opens every connection eagerly at construction. Request handlers hold
    a connection and then take a nested one (audit write, bucket guard,
    metadata lookup), so (a)+(b) would raise "pool exhausted" under modest
    concurrency, and (c) would stop the API booting while a shard is down.
    """

    def __init__(self, name: str, config: dict, size: int):
        self.name, self.config, self.size = name, config, size
        self._idle: queue.LifoQueue = queue.LifoQueue()
        self._created = 0
        self._lock = threading.Lock()

    IDLE_PING_SECONDS = 10.0

    def _connect(self):
        conn = mysql.connector.connect(**self.config)
        _prime_session(conn)
        return conn

    def get_connection(self, timeout: float = POOL_ACQUIRE_TIMEOUT_SECONDS) -> _PooledConnection:
        try:
            conn = self._idle.get_nowait()
        except queue.Empty:
            conn = None
            with self._lock:
                grow = self._created < self.size
                if grow:
                    self._created += 1
            if grow:
                try:
                    conn = self._connect()
                except Exception:
                    with self._lock:
                        self._created -= 1
                    raise
            else:
                try:
                    conn = self._idle.get(timeout=timeout)
                except queue.Empty as exc:
                    raise PoolExhausted(f"{self.name}: no connection free after {timeout}s") from exc
        try:
            # Ping only connections that sat idle (the server may have dropped
            # them); a hot connection would pay a round trip for nothing.
            if time.monotonic() - getattr(conn, "_olympia_used", 0.0) > self.IDLE_PING_SECONDS and not conn.is_connected():
                conn.reconnect(attempts=1)
                _prime_session(conn)
        except Exception:
            self._discard(conn)
            raise
        return _PooledConnection(self, conn)

    def release(self, conn) -> None:
        try:
            if conn.in_transaction:
                conn.rollback()
            if getattr(conn, "_olympia_dirty", False):
                conn.reset_session()  # undo session variables a caller changed
                _prime_session(conn)
                conn._olympia_dirty = False
            conn._olympia_used = time.monotonic()
            self._idle.put(conn)
        except Exception:
            self._discard(conn)

    def _discard(self, conn) -> None:
        with self._lock:
            self._created -= 1
        try:
            conn.close()
        except Exception:
            pass

    def flush(self) -> int:
        """Drop every idle connection (e.g. after the node restarted)."""
        dropped = 0
        while True:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                return dropped
            self._discard(conn)
            dropped += 1

    def stats(self) -> dict:
        return {"size": self.size, "open": self._created, "idle": self._idle.qsize()}


_pools: dict[str, NodePool] = {}
_pool_lock = threading.Lock()


def shard_node_name(shard_id: int, replica: bool = False) -> str:
    return f"shard-{shard_id}{'-replica' if replica else ''}"


def _node_config(node: str) -> tuple[dict, int]:
    if node == PRIMARY_NODE:
        return DB_CONFIG_AUTH, max(AUTH_DB_POOL_SIZE, META_DB_POOL_SIZE)
    if node == "primary-meta":
        return DB_CONFIG_META, META_DB_POOL_SIZE
    shard_part = node.split("-")
    shard_id = int(shard_part[1])
    shard = _shard(shard_id)
    if node.endswith("-replica"):
        if shard.replica is None:
            raise NodeUnavailable(node, "not configured")
        return shard.replica.as_connect_kwargs(), SHARD_DB_POOL_SIZE
    return shard.primary.as_connect_kwargs(), SHARD_DB_POOL_SIZE


def _shard(shard_id: int):
    if shard_id < 0 or shard_id >= len(SHARD_NODES):
        raise ValueError(f"Unknown shard_id {shard_id}")
    return SHARD_NODES[shard_id]


def is_connectivity_error(exc: BaseException) -> bool:
    if isinstance(exc, NodeUnavailable):
        return True
    if isinstance(exc, (mysql_errors.InterfaceError, mysql_errors.OperationalError)):
        # Client-side errors with no server code (e.g. "MySQL Connection not
        # available." from cursor() on a dead socket) carry errno -1.
        return getattr(exc, "errno", None) in _CONNECTIVITY_ERRNOS | {None, -1}
    return getattr(exc, "errno", None) in _CONNECTIVITY_ERRNOS


def _get_pool(node: str) -> NodePool:
    pool = _pools.get(node)
    if pool is not None:
        return pool
    with _pool_lock:
        pool = _pools.get(node)
        if pool is None:
            config, size = _node_config(node)
            pool = NodePool(node, config, size)
            _pools[node] = pool
    return pool


def flush_node(node: str) -> None:
    """Forget idle connections to ``node`` (and its sibling pool on the primary)."""
    names = [node] + (["primary-meta"] if node == PRIMARY_NODE else [])
    for name in names:
        pool = _pools.get(name)
        if pool is not None and pool.flush():
            REGISTRY.event("pool", f"{name}: dropped stale idle connections")


def _connection_lost(node: str, exc: BaseException) -> NodeUnavailable:
    """A pooled connection died (node restarted / network blip)."""
    REGISTRY.breaker(node).record_failure(str(exc))
    flush_node(node)
    return NodeUnavailable(node, "connection lost")


def pool_stats() -> dict:
    return {name: pool.stats() for name, pool in sorted(_pools.items())}


def acquire(node: str):
    """Get a pooled connection for ``node`` honouring its circuit breaker."""
    breaker = REGISTRY.breaker(node)
    if not breaker.allow():
        REGISTRY.incr(f"rejected:{node}")
        raise NodeUnavailable(node, "circuit open")
    started = time.perf_counter()
    try:
        conn = _get_pool(node).get_connection()
    except PoolExhausted:
        REGISTRY.incr(f"pool-exhausted:{node}")
        raise
    except Exception as exc:
        if is_connectivity_error(exc):
            breaker.record_failure(str(exc))
            REGISTRY.observe(node, (time.perf_counter() - started) * 1000, ok=False)
            REGISTRY.event("node-error", f"{node}: {str(exc)[:120]}")
            raise NodeUnavailable(node, "unreachable") from exc
        raise
    breaker.record_success()
    return conn


# ---------------------------------------------------------------------------
# Cursor helpers
# ---------------------------------------------------------------------------
def apply_api_context(cursor) -> None:
    cursor.execute("SET @api_context = %s", (_api_secret,))


def _prime_session(conn) -> None:
    """Set the tamper-detection context once per physical connection."""
    cur = conn.cursor()
    try:
        apply_api_context(cur)
    finally:
        cur.close()


def _open_cursor(conn):
    return conn.cursor(dictionary=True)


@contextmanager
def node_cursor(node: str, *, autocommit_on_exit: bool = True):
    conn = acquire(node)
    try:
        cursor = _open_cursor(conn)
    except Exception as exc:
        conn.close()
        if is_connectivity_error(exc):
            raise _connection_lost(node, exc) from exc
        raise
    started = time.perf_counter()
    ok = True
    try:
        yield conn, cursor
        if cursor.with_rows:
            cursor.fetchall()
        if autocommit_on_exit:
            conn.commit()
    except Exception as exc:
        ok = not is_connectivity_error(exc)
        try:
            conn.rollback()
        except Exception:
            pass
        if not ok and not isinstance(exc, NodeUnavailable):
            # Surface as NodeUnavailable -> HTTP 503 + Retry-After, and drop
            # the pool's other (equally dead) idle connections.
            raise _connection_lost(node, exc) from exc
        raise
    finally:
        REGISTRY.observe(node, (time.perf_counter() - started) * 1000, ok)
        try:
            cursor.close()
        except Exception:
            pass
        conn.close()


@asynccontextmanager
async def _request_cursor(node: str):
    """Request-scoped cursor dependency that cannot leak on client disconnect.

    FastAPI 0.110 runs the teardown of a *sync* ``yield`` dependency only for
    ``Exception``. When a client disconnects mid-request the task is
    cancelled (``CancelledError`` is a ``BaseException``), the teardown is
    skipped, and the pooled connection would stay checked out with an open
    transaction, holding metadata locks until the GC collects it.

    As an async generator the ``finally`` always runs; the blocking
    commit/rollback is pushed to a worker thread inside a shielded cancel
    scope so cancellation cannot interrupt it.
    """
    conn = await anyio.to_thread.run_sync(acquire, node)
    try:
        cursor = _open_cursor(conn)
    except Exception as exc:
        conn.close()
        if is_connectivity_error(exc):
            raise _connection_lost(node, exc) from exc
        raise
    started = time.perf_counter()
    outcome: BaseException | None = None
    try:
        yield cursor
    except BaseException as exc:
        outcome = exc
        raise
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(_finish_request_cursor, node, conn, cursor, outcome, started)


def _finish_request_cursor(node: str, conn, cursor, outcome, started: float) -> None:
    ok = True
    try:
        if outcome is None:
            if cursor.with_rows:
                cursor.fetchall()
            conn.commit()
        else:
            ok = not is_connectivity_error(outcome) if isinstance(outcome, Exception) else True
            conn.rollback()
    except Exception as exc:
        ok = not is_connectivity_error(exc)
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        REGISTRY.observe(node, (time.perf_counter() - started) * 1000, ok)
        try:
            cursor.close()
        except Exception:
            pass
        conn.close()


async def get_auth_db():
    """FastAPI dependency: cursor into the auth DB on the primary."""
    async with _request_cursor(PRIMARY_NODE) as cursor:
        yield cursor


async def get_track_db():
    """FastAPI dependency: cursor into the metadata DB on the primary."""
    async with _request_cursor("primary-meta") as cursor:
        yield cursor


get_meta_db = get_track_db


async def get_cross_db():
    """Cursor on the primary with olympia_auth as default DB.

    Auth and metadata live on the same primary server, so a single
    transaction can touch both (metadata tables must be schema-qualified).
    Shard rows are *never* written through this cursor - they live on other
    servers and are coordinated by sagas (``services/saga.py``).
    """
    async with _request_cursor(PRIMARY_NODE) as cursor:
        yield cursor


@contextmanager
def meta_cursor():
    with node_cursor("primary-meta") as pair:
        yield pair


@contextmanager
def auth_cursor():
    with node_cursor(PRIMARY_NODE) as pair:
        yield pair


@contextmanager
def shard_cursor(shard_id: int):
    """Read/write cursor on the shard's primary."""
    _shard(shard_id)
    REGISTRY.incr(f"route:shard-{shard_id}:primary")
    with node_cursor(shard_node_name(shard_id)) as pair:
        yield pair


def replica_usable(shard_id: int) -> bool:
    node = _shard(shard_id)
    if node.replica is None:
        return False
    name = shard_node_name(shard_id, replica=True)
    lag = REGISTRY.replica_lag.get(name)
    return (
        REGISTRY.breaker(name).state != "OPEN"
        and lag is not None
        and lag <= MAX_REPLICA_LAG_SECONDS
    )


@contextmanager
def shard_read_cursor(shard_id: int, *, prefer_replica: bool = False):
    """Read-only cursor with replica routing and automatic failover.

    * ``prefer_replica=True`` (fan-out / analytics) reads from the replica
      when it is healthy and within ``MAX_REPLICA_LAG_SECONDS``.
    * If the shard primary is down (circuit open, or the connection attempt
      fails) the read fails over to the replica: stale-but-available beats
      unavailable for reads. Writes never fail over (see ``shard_cursor``).
    """
    shard = _shard(shard_id)
    primary_name = shard_node_name(shard_id)
    replica_name = shard_node_name(shard_id, replica=True) if shard.replica is not None else None
    primary_down = REGISTRY.breaker(primary_name).state == "OPEN"

    if replica_name and primary_down:
        order = [replica_name]
        REGISTRY.incr(f"failover:shard-{shard_id}")
    elif replica_name and READ_FROM_REPLICAS and prefer_replica and replica_usable(shard_id):
        order = [replica_name, primary_name]
    else:
        order = [primary_name] + ([replica_name] if replica_name else [])

    for index, node in enumerate(order):
        yielded = False
        try:
            with node_cursor(node) as pair:
                yielded = True
                REGISTRY.incr(f"route:shard-{shard_id}:{'replica' if node.endswith('-replica') else 'primary'}")
                yield pair
            return
        except NodeUnavailable:
            if yielded or index == len(order) - 1:
                raise
            if node == primary_name:
                REGISTRY.incr(f"failover:shard-{shard_id}")
                REGISTRY.event("failover", f"shard-{shard_id} primary unreachable; reading from replica")


def get_shard_db_name(shard_id: int) -> str:
    try:
        return TRACK_SHARD_DBS[shard_id]
    except IndexError as exc:
        raise ValueError(f"Unknown shard_id {shard_id}") from exc


# Pool accessors used by maintenance scripts.
def get_auth_pool():
    return _get_pool(PRIMARY_NODE)


def get_meta_pool():
    return _get_pool("primary-meta")


def get_shard_pool(shard_id: int):
    return _get_pool(shard_node_name(shard_id))


# ---------------------------------------------------------------------------
# Health probes (used by /health and the background monitor)
# ---------------------------------------------------------------------------
def probe_node(node: str) -> dict:
    """Open a *fresh* connection (bypassing the pool) and run a cheap query."""
    try:
        config, _ = _node_config(node)
    except NodeUnavailable as exc:
        return {"status": "not-configured", "error": str(exc)}
    started = time.perf_counter()
    breaker = REGISTRY.breaker(node)
    try:
        conn = mysql.connector.connect(**{**config, "connection_timeout": 2})
        try:
            cur = conn.cursor(dictionary=True)
            cur.execute("SELECT 1 AS ok")
            cur.fetchall()
            info: dict = {"status": "ok"}
            if node.endswith("-replica"):
                cur.execute("SHOW REPLICA STATUS")
                status = cur.fetchone()
                if status:
                    lag = status.get("Seconds_Behind_Source")
                    running = status.get("Replica_IO_Running") == "Yes" and status.get("Replica_SQL_Running") == "Yes"
                    info["replication_running"] = running
                    info["lag_seconds"] = lag
                    REGISTRY.replica_lag[node] = lag if running else None
                else:
                    info["replication_running"] = False
                    REGISTRY.replica_lag[node] = None
            cur.close()
        finally:
            conn.close()
        breaker.record_success()
        info["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return info
    except Exception as exc:
        breaker.force_open(str(exc)) if is_connectivity_error(exc) else breaker.record_failure(str(exc))
        if node.endswith("-replica"):
            REGISTRY.replica_lag[node] = None
        return {"status": "down", "error": str(exc)[:200]}


def all_node_names() -> list[str]:
    names = [PRIMARY_NODE]
    for node in SHARD_NODES:
        names.append(shard_node_name(node.shard_id))
        if node.replica is not None:
            names.append(shard_node_name(node.shard_id, replica=True))
    return names


def ping_track_topology() -> dict[str, str]:
    return {name: probe_node(name)["status"] for name in all_node_names()}
