"""Bucket-based shard map (directory sharding over fixed virtual buckets).

``bucket = MemberID % VIRTUAL_BUCKETS`` is fixed forever; the *placement* of
each bucket lives in ``olympia_track.shard_map`` on the primary:

    bucket_id | shard_id | version

Reads use an in-process copy of the map refreshed every
``SHARD_MAP_TTL_SECONDS``. Writes go through :func:`member_write_route`, which
takes a **shared row lock** on the bucket's map row on the primary for the
whole duration of the shard write. The rebalancer takes an **exclusive** lock
on the same row while it copies a bucket and flips its owner, so:

* in-flight writes to a bucket finish before the move starts;
* writes that arrive during the move wait (bounded by
  ``BUCKET_LOCK_WAIT_SECONDS``, then HTTP 503 + Retry-After);
* after the flip, waiting writers read the *new* owner from the locked row.

No write can land on the old owner after its rows were copied, which is the
lost-update hazard of naive resharding.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterable

from fastapi import HTTPException
from mysql.connector import errors as mysql_errors

from app.config import (
    BUCKET_LOCK_WAIT_SECONDS,
    INITIAL_ACTIVE_SHARDS,
    SHARD_MAP_TTL_SECONDS,
    VIRTUAL_BUCKETS,
)
from app.database import meta_cursor, node_cursor
from app.services.resilience import REGISTRY


def bucket_of(member_id: int) -> int:
    return int(member_id) % VIRTUAL_BUCKETS


def default_assignment(active_shards: Iterable[int] = INITIAL_ACTIVE_SHARDS) -> dict[int, int]:
    shards = sorted(active_shards)
    return {bucket: shards[bucket % len(shards)] for bucket in range(VIRTUAL_BUCKETS)}


class ShardMap:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._map: dict[int, int] = default_assignment()
        self._version = 0
        self._loaded_at = 0.0
        self._loaded_once = False

    def _refresh(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self._loaded_once and now - self._loaded_at < SHARD_MAP_TTL_SECONDS:
            return
        with self._lock:
            if not force and self._loaded_once and time.monotonic() - self._loaded_at < SHARD_MAP_TTL_SECONDS:
                return
            try:
                with meta_cursor() as (_, db):
                    db.execute("SELECT bucket_id, shard_id, version FROM shard_map")
                    rows = db.fetchall()
            except Exception as exc:  # keep serving the last known map
                REGISTRY.event("shard-map", f"refresh failed, using cached map: {exc}")
                self._loaded_at = time.monotonic()
                return
            if rows:
                self._map = {int(r["bucket_id"]): int(r["shard_id"]) for r in rows}
                self._version = max(int(r["version"]) for r in rows)
            self._loaded_at = time.monotonic()
            self._loaded_once = True

    def invalidate(self) -> None:
        self._loaded_at = 0.0

    def shard_for_bucket(self, bucket: int) -> int:
        self._refresh()
        return self._map[bucket]

    def shard_for_member(self, member_id: int) -> int:
        return self.shard_for_bucket(bucket_of(member_id))

    def buckets_of(self, shard_id: int) -> list[int]:
        self._refresh()
        return sorted(b for b, s in self._map.items() if s == shard_id)

    def active_shards(self) -> list[int]:
        self._refresh()
        return sorted(set(self._map.values()))

    def snapshot(self, force: bool = False) -> dict:
        self._refresh(force=force)
        per_shard: dict[int, list[int]] = {}
        for bucket, shard in sorted(self._map.items()):
            per_shard.setdefault(shard, []).append(bucket)
        return {
            "virtual_buckets": VIRTUAL_BUCKETS,
            "version": self._version,
            "buckets": dict(self._map),
            "buckets_per_shard": {str(k): v for k, v in sorted(per_shard.items())},
        }


SHARD_MAP = ShardMap()


def compute_shard_id(member_id: int) -> int:
    return SHARD_MAP.shard_for_member(member_id)


def active_shard_ids() -> list[int]:
    return SHARD_MAP.active_shards()


class BucketBusy(HTTPException):
    def __init__(self, bucket: int):
        super().__init__(
            status_code=503,
            detail=f"Bucket {bucket} is being rebalanced; retry shortly.",
            headers={"Retry-After": "1"},
        )


@contextmanager
def member_write_route(member_id: int):
    """Yield ``(shard_id, primary_cursor)`` for ``member_id`` while pinning its bucket.

    The shared lock is held on the primary until the ``with`` block exits, so
    the shard write inside the block cannot race with a bucket move.
    """
    bucket = bucket_of(member_id)
    with node_cursor("primary-meta") as (conn, db):
        conn.mark_dirty()
        db.execute("SET SESSION innodb_lock_wait_timeout = %s", (BUCKET_LOCK_WAIT_SECONDS,))
        try:
            db.execute(
                "SELECT shard_id FROM shard_map WHERE bucket_id = %s FOR SHARE",
                (bucket,),
            )
        except mysql_errors.DatabaseError as exc:
            if getattr(exc, "errno", None) in (1205, 3572):  # lock wait timeout / NOWAIT
                REGISTRY.incr("write-blocked-by-rebalance")
                raise BucketBusy(bucket) from exc
            raise
        row = db.fetchone()
        if row is None:
            raise RuntimeError(f"shard_map has no entry for bucket {bucket}; run bootstrap.")
        shard_id = int(row["shard_id"])
        REGISTRY.incr(f"write:shard-{shard_id}")
        # The same primary transaction is handed to the caller so locator /
        # saga updates commit atomically with the release of the bucket pin.
        yield shard_id, db
