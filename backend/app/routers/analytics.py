"""Cross-shard analytics, served from read replicas.

Leaderboards are a classic scatter-gather problem: each shard returns its
local top-N, the router merges them into the global top-N. Correct because
the global top-N is always contained in the union of the per-shard top-Ns.
"""

from __future__ import annotations

import heapq
from collections import defaultdict

from fastapi import APIRouter, Depends, Query, Request

from app.auth.dependencies import get_current_user
from app.database import meta_cursor
from app.services.sharding import attach_debug_headers, fanout_rows, parallel_map, query_shard_all, scoped_sql, shard_ids, stringify_dates

router = APIRouter()

LOWER_IS_BETTER = ("time",)


@router.get("/metrics", description="**Access:** Any authenticated user. Distinct metric names across all shards.")
def metric_names(request: Request, _: dict = Depends(get_current_user)):
    attach_debug_headers(request, fanout=shard_ids())
    rows = fanout_rows("SELECT MetricName, COUNT(*) AS n FROM PerformanceLog WHERE {OWNED:MemberID} GROUP BY MetricName", prefer_replica=True)
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        counts[row["MetricName"]] += int(row["n"])
    return {"data": [{"metric": k, "samples": v} for k, v in sorted(counts.items())]}


@router.get("/leaderboard", description="**Access:** Any authenticated user. Global top-N for a metric (per-shard top-N, merged).")
def leaderboard(
    request: Request,
    metric: str = Query(...),
    limit: int = Query(10, ge=1, le=100),
    _: dict = Depends(get_current_user),
):
    ascending = any(word in metric.lower() for word in LOWER_IS_BETTER)
    agg, order = ("MIN", "ASC") if ascending else ("MAX", "DESC")
    sql = f"""
        SELECT pl.MemberID, m.Name, {agg}(pl.MetricValue) AS best, COUNT(*) AS samples
        FROM PerformanceLog pl JOIN Member m ON m.MemberID = pl.MemberID
        WHERE pl.MetricName = %s AND {{OWNED:pl.MemberID}}
        GROUP BY pl.MemberID, m.Name
        ORDER BY best {order}, pl.MemberID
        LIMIT %s
    """
    targets = shard_ids()
    attach_debug_headers(request, fanout=targets)
    per_shard = parallel_map(lambda s: query_shard_all(s, scoped_sql(sql, s), (metric, limit), prefer_replica=True), targets)
    candidates = []
    for shard_id, rows in per_shard.items():
        for row in rows:
            row["shard_id"] = shard_id
            row["best"] = float(row["best"])
            candidates.append(row)
    key = (lambda r: (r["best"], r["MemberID"])) if ascending else (lambda r: (-r["best"], r["MemberID"]))
    top = heapq.nsmallest(limit, candidates, key=key)
    for rank, row in enumerate(top, 1):
        row["rank"] = rank
    return {
        "metric": metric,
        "order": "lower is better" if ascending else "higher is better",
        "shards_queried": targets,
        "candidates_merged": len(candidates),
        "data": top,
    }


@router.get("/summary", description="**Access:** Any authenticated user. League-wide aggregates computed per shard and combined.")
def summary(request: Request, _: dict = Depends(get_current_user)):
    targets = shard_ids()
    attach_debug_headers(request, fanout=targets)

    def per_shard(shard_id: int) -> dict:
        q = lambda sql: query_shard_all(shard_id, scoped_sql(sql, shard_id), prefer_replica=True)  # noqa: E731
        return {
            "members": q("SELECT Role, COUNT(*) AS n FROM Member WHERE {OWNED:MemberID} GROUP BY Role"),
            "logs": q("SELECT COUNT(*) AS n FROM PerformanceLog WHERE {OWNED:MemberID}")[0]["n"],
            "active_injuries": q("SELECT COUNT(*) AS n FROM MedicalRecord WHERE Status = 'Active' AND {OWNED:MemberID}")[0]["n"],
            "open_issues": q("SELECT COALESCE(SUM(Quantity),0) AS n FROM EquipmentIssue WHERE ReturnDate IS NULL AND {OWNED:MemberID}")[0]["n"],
        }

    results = parallel_map(per_shard, targets)
    roles: dict[str, int] = defaultdict(int)
    totals = {"performance_logs": 0, "active_injuries": 0, "equipment_out": 0}
    breakdown = {}
    for shard_id, res in results.items():
        n_members = 0
        for row in res["members"]:
            roles[row["Role"]] += int(row["n"])
            n_members += int(row["n"])
        totals["performance_logs"] += int(res["logs"])
        totals["active_injuries"] += int(res["active_injuries"])
        totals["equipment_out"] += int(res["open_issues"])
        breakdown[str(shard_id)] = {"members": n_members, "performance_logs": int(res["logs"])}
    with meta_cursor() as (_, db):
        db.execute("SELECT COUNT(*) AS teams FROM Team")
        teams = db.fetchone()["teams"]
        db.execute("SELECT Status, COUNT(*) AS n FROM Event GROUP BY Status")
        events = stringify_dates(db.fetchall())
    return {
        "members_by_role": dict(roles),
        **totals,
        "teams": teams,
        "events_by_status": {r["Status"]: r["n"] for r in events},
        "per_shard": breakdown,
    }
