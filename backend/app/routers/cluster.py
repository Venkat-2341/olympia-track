"""Cluster operations API: topology, health, rebalancing, consistency, sagas."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.auth.dependencies import require_admin
from app.config import (
    BUCKET_LOCK_WAIT_SECONDS,
    DB_BASE_CONFIG,
    MAX_REPLICA_LAG_SECONDS,
    READ_FROM_REPLICAS,
    SHARD_MAP_TTL_SECONDS,
    SHARD_NODES,
    VIRTUAL_BUCKETS,
)
from app.database import PRIMARY_NODE, meta_cursor, pool_stats, shard_cursor, shard_node_name
from app.services.audit import audit_writer_stats
from app.services import member_lifecycle, monitor, rebalancer, reconciler, saga
from app.services.resilience import REGISTRY
from app.services.sharding import parallel_map, stringify_dates
from app.services.topology import SHARD_MAP, bucket_of

router = APIRouter()


def _node_rows() -> list[dict]:
    registry = REGISTRY.snapshot()
    def row(name: str, label: str, role: str, shard_id=None) -> dict:
        reg = registry.get(name, {})
        return {
            "name": name,
            "role": role,
            "shard_id": shard_id,
            "address": label,
            "probe": monitor.LAST_PROBE.get(name, {"status": "unknown"}),
            "circuit": reg.get("circuit", {"state": "CLOSED"}),
            "metrics": reg.get("metrics", {}),
        }

    rows = [row(PRIMARY_NODE, f"{DB_BASE_CONFIG['host']}:{DB_BASE_CONFIG['port']}", "primary (auth + metadata)")]
    for node in SHARD_NODES:
        rows.append(row(shard_node_name(node.shard_id), node.primary.label, "shard primary", node.shard_id))
        if node.replica is not None:
            rows.append(row(shard_node_name(node.shard_id, True), node.replica.label, "shard replica", node.shard_id))
    return rows


def _shard_row_counts() -> dict:
    snapshot = SHARD_MAP.snapshot()
    owned = {int(k) for k in snapshot["buckets_per_shard"]}

    def count(shard_id: int) -> dict:
        try:
            with shard_cursor(shard_id) as (_, db):
                out = {}
                for table in ("Member", "TeamMember", "PerformanceLog", "MedicalRecord", "EquipmentIssue"):
                    db.execute(f"SELECT COUNT(*) AS n FROM {table}")
                    out[table] = db.fetchone()["n"]
                return out
        except Exception as exc:
            return {"error": str(exc)[:120]}

    targets = sorted(owned | {n.shard_id for n in SHARD_NODES if monitor.LAST_PROBE.get(shard_node_name(n.shard_id), {}).get("status") == "ok"})
    return {str(k): v for k, v in parallel_map(count, targets).items()}


@router.get("/status", description="**Access:** Admin. Live topology, health, routing metrics and bucket map.")
def cluster_status(_: dict = Depends(require_admin)):
    return {
        "nodes": _node_rows(),
        "shard_map": SHARD_MAP.snapshot(),
        "row_counts": _shard_row_counts(),
        "counters": dict(sorted(REGISTRY.counters.items())),
        "fanout": REGISTRY.snapshot().get("fanout", {}).get("metrics"),
        "events": list(REGISTRY.events)[:30],
        "rebalance": rebalancer.status(),
        "audit_group_commit": audit_writer_stats(),
        "pools": pool_stats(),
        "settings": {
            "virtual_buckets": VIRTUAL_BUCKETS,
            "read_from_replicas": READ_FROM_REPLICAS,
            "max_replica_lag_seconds": MAX_REPLICA_LAG_SECONDS,
            "shard_map_ttl_seconds": SHARD_MAP_TTL_SECONDS,
            "bucket_lock_wait_seconds": BUCKET_LOCK_WAIT_SECONDS,
        },
    }


@router.get("/route/{member_id}", description="**Access:** Admin. Explain how a MemberID is routed.")
def explain_route(member_id: int, _: dict = Depends(require_admin)):
    bucket = bucket_of(member_id)
    shard_id = SHARD_MAP.shard_for_bucket(bucket)
    node = SHARD_NODES[shard_id]
    return {
        "member_id": member_id,
        "bucket": bucket,
        "formula": f"{member_id} % {VIRTUAL_BUCKETS} = {bucket}",
        "shard_id": shard_id,
        "primary": node.primary.label,
        "replica": node.replica.label if node.replica else None,
        "map_version": SHARD_MAP.snapshot()["version"],
    }


class RebalanceRequest(BaseModel):
    target_shards: list[int]
    dry_run: bool = False


@router.post("/rebalance", description="**Access:** Admin. Move buckets online so they are spread evenly over `target_shards`.")
def rebalance(body: RebalanceRequest, _: dict = Depends(require_admin)):
    try:
        if body.dry_run:
            return {"plan": rebalancer.plan_moves(body.target_shards)}
        return rebalancer.start_rebalance_async(body.target_shards)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/rebalance", description="**Access:** Admin. Progress of the current/last rebalance.")
def rebalance_status(_: dict = Depends(require_admin)):
    state = rebalancer.status()
    with meta_cursor() as (_c, db):
        db.execute("SELECT * FROM rebalance_log ORDER BY id DESC LIMIT 20")
        state["journal"] = stringify_dates(db.fetchall())
    return state


@router.post("/reconcile", description="**Access:** Admin. Cross-check primary metadata against shard contents; optionally repair drift.")
def reconcile(repair: bool = Query(False), _: dict = Depends(require_admin)):
    return reconciler.check(repair=repair)


@router.get("/sagas", description="**Access:** Admin. Saga counts and any open/failed sagas.")
def sagas(_: dict = Depends(require_admin)):
    return saga.saga_stats()


@router.post("/sagas/recover", description="**Access:** Admin. Run the saga recovery pass now.")
def recover_sagas(older_than_seconds: int = Query(30, ge=0), _: dict = Depends(require_admin)):
    return saga.recover_stale(older_than_seconds)


@router.get("/tamper", description="**Access:** Admin. Direct (non-API) modifications detected on every node.")
def tamper_log(_: dict = Depends(require_admin)):
    from app.database import auth_cursor

    out = []
    with auth_cursor() as (_c, db):
        db.execute("SELECT * FROM direct_modification_log ORDER BY id DESC LIMIT 50")
        for row in db.fetchall():
            out.append({**row, "node": PRIMARY_NODE})

    def read(shard_id: int) -> list[dict]:
        try:
            with shard_cursor(shard_id) as (_c, db):
                db.execute("SELECT * FROM direct_modification_log ORDER BY id DESC LIMIT 50")
                return [{**row, "node": shard_node_name(shard_id)} for row in db.fetchall()]
        except Exception:
            return []

    for rows in parallel_map(read, [n.shard_id for n in SHARD_NODES]).values():
        out.extend(rows)
    out.sort(key=lambda r: r["detected_at"], reverse=True)
    return {"count": len(out), "data": stringify_dates(out[:100])}


@router.post("/fault/{name}", description="Test-only: arm a crash-after-shard-commit fault (requires FAULT_INJECTION=1).")
def arm_fault(name: str, _: dict = Depends(require_admin)):
    if os.getenv("FAULT_INJECTION") != "1":
        raise HTTPException(status_code=404, detail="Fault injection disabled")
    member_lifecycle.arm_fault(name)
    return {"armed": name}
