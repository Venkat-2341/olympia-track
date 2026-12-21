from __future__ import annotations
import hashlib
import mysql.connector
from app.config import DB_CONFIG_META, TRACK_META_DB


def _is_duplicate_key_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return "duplicate" in message and ("primary" in message or "unique" in message or "for key" in message)


def _lock_name(next_id_sql: str) -> str:
    digest = hashlib.sha1(next_id_sql.encode("utf-8")).hexdigest()[:16]
    return f"idgen:{digest}"


def _fresh_track_connection():
    conn = mysql.connector.connect(**DB_CONFIG_META)
    conn.autocommit = True
    return conn


def allocate_global_id(db, entity_name: str, requested_id: int | None = None) -> int:
    db.execute(
        f"SELECT next_id FROM {TRACK_META_DB}.id_counters WHERE entity_name = %s FOR UPDATE",
        (entity_name,),
    )
    row = db.fetchone()
    if not row:
        raise RuntimeError(f"Missing id counter seed for {entity_name}.")

    current_next_id = int(row["next_id"])
    if requested_id is not None:
        if requested_id >= current_next_id:
            db.execute(
                f"UPDATE {TRACK_META_DB}.id_counters SET next_id = %s WHERE entity_name = %s",
                (requested_id + 1, entity_name),
            )
        return requested_id

    db.execute(
        f"UPDATE {TRACK_META_DB}.id_counters SET next_id = %s WHERE entity_name = %s",
        (current_next_id + 1, entity_name),
    )
    return current_next_id


def allocate_id(entity_name: str, requested_id: int | None = None) -> int:
    """Allocate a global id in its own short transaction.

    The old code ran ``SELECT ... FOR UPDATE`` on ``id_counters`` inside the
    request's transaction, so the counter row stayed locked for the whole
    request (including the remote shard write) and every insert of that
    entity was serialised. Committing immediately keeps the lock for
    microseconds; a gap left by a failed insert is harmless.
    """
    from app.database import meta_cursor

    with meta_cursor() as (_, db):
        return allocate_global_id(db, entity_name, requested_id=requested_id)


def insert_with_generated_id(
    track_db,
    *,
    requested_id: int | None,
    next_id_sql: str,
    next_id_key: str = "nid",
    insert_fn,
    max_attempts: int = 3,
) -> int:
    if requested_id is not None:
        insert_fn(requested_id)
        return requested_id
    last_exc: Exception | None = None
    lock_name = _lock_name(next_id_sql)
    lock_conn = _fresh_track_connection()
    lock_db = lock_conn.cursor(dictionary=True)
    try:
        lock_db.execute("SELECT GET_LOCK(%s, %s) AS acquired", (lock_name, 10))
        lock_row = lock_db.fetchone()
        if not lock_row or lock_row.get("acquired") != 1:
            raise RuntimeError(f"Could not acquire ID-generation lock: {lock_name}")
        for _ in range(max_attempts):
            lock_db.execute(next_id_sql)
            generated_id = lock_db.fetchone()[next_id_key]
            try:
                insert_fn(generated_id)
                return generated_id
            except Exception as exc:
                last_exc = exc
                if not _is_duplicate_key_error(exc):
                    raise
    finally:
        try:
            lock_db.execute("SELECT RELEASE_LOCK(%s) AS released", (lock_name,))
            lock_db.fetchone()
        except Exception:
            pass
        lock_db.close()
        lock_conn.close()
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Failed to generate an ID for insert.")
