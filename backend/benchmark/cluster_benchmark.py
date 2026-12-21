#!/usr/bin/env python3
"""Benchmarks for the distributed features (run against `docker compose up`).

    cd backend && python benchmark/cluster_benchmark.py

1. Scatter-gather: serial vs parallel fan-out over the shard primaries.
2. Read routing: fan-out on primaries vs replicas while a writer loads the primaries.
3. API latency for point reads (single shard) vs fan-out reads (all shards).
4. Online rebalance: rows moved and per-bucket write pause (from rebalance_log).

Writes results to benchmark/results/cluster_benchmark.{json,md}.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

import httpx  # noqa: E402

from app.database import shard_cursor  # noqa: E402
from app.services import sharding  # noqa: E402

API = os.getenv("API_URL", "http://127.0.0.1:8000")
ITER = int(os.getenv("BENCH_ITERATIONS", "40"))
RESULTS = BACKEND / "benchmark" / "results"


def timed(fn, n=ITER) -> dict:
    fn()  # warm-up (pools, caches)
    samples = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t) * 1000)
    samples.sort()
    return {
        "p50_ms": round(statistics.median(samples), 2),
        "p95_ms": round(samples[int(0.95 * (len(samples) - 1))], 2),
        "mean_ms": round(statistics.mean(samples), 2),
    }


QUERIES = {
    "list all members (JOIN-free scan)": "SELECT * FROM Member",
    "per-member best metric (GROUP BY)": (
        "SELECT pl.MemberID, m.Name, MAX(pl.MetricValue) AS best FROM PerformanceLog pl "
        "JOIN Member m ON m.MemberID = pl.MemberID GROUP BY pl.MemberID, m.Name"
    ),
    "active equipment totals (aggregate)": (
        "SELECT EquipmentID, SUM(Quantity) q FROM EquipmentIssue WHERE ReturnDate IS NULL GROUP BY EquipmentID"
    ),
}


def bench_fanout() -> list[dict]:
    rows = []
    for label, sql in QUERIES.items():
        serial = timed(lambda: sharding.fanout_rows_sequential(sql))
        parallel = timed(lambda: sharding.fanout_rows(sql))
        rows.append({
            "query": label,
            "serial": serial,
            "parallel": parallel,
            "speedup_p50": round(serial["p50_ms"] / parallel["p50_ms"], 2),
        })
    return rows


def bench_replica_offload() -> dict:
    """Fan-out reads on primaries vs replicas while writers hammer the primaries."""
    stop = threading.Event()

    def writer():
        while not stop.is_set():
            for shard_id in sharding.shard_ids():
                with shard_cursor(shard_id) as (_, db):
                    db.execute("SELECT BENCHMARK(200000, SHA2('olympia', 256))")
                    db.fetchall()

    threads = [threading.Thread(target=writer, daemon=True) for _ in range(6)]
    for t in threads:
        t.start()
    time.sleep(1)
    sql = QUERIES["per-member best metric (GROUP BY)"]
    try:
        primary = timed(lambda: sharding.fanout_rows(sql, prefer_replica=False), n=ITER // 2)
        replica = timed(lambda: sharding.fanout_rows(sql, prefer_replica=True), n=ITER // 2)
    finally:
        stop.set()
        for t in threads:
            t.join()
    return {"query": "per-member best metric (GROUP BY)", "background_load": "6 CPU-bound sessions on each shard primary",
            "primaries": primary, "replicas": replica}


def bench_api() -> dict:
    client = httpx.Client(base_url=API, timeout=30)
    client.post("/auth/login", json={"username": "vikram_admin", "password": "admin123"})
    point = timed(lambda: client.get("/api/members/7").raise_for_status())
    fanout = timed(lambda: client.get("/api/analytics/leaderboard", params={"metric": "Points Per Game"}).raise_for_status())

    # concurrent point reads
    def worker(_):
        c = httpx.Client(base_url=API, timeout=30)
        c.post("/auth/login", json={"username": "vikram_admin", "password": "admin123"})
        lat = []
        for member_id in range(1, 41):
            t = time.perf_counter()
            c.get(f"/api/members/{member_id if member_id <= 20 else 1000 + member_id}")
            lat.append((time.perf_counter() - t) * 1000)
        return lat

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=16) as pool:
        latencies = sorted(x for lat in pool.map(worker, range(16)) for x in lat)
    elapsed = time.perf_counter() - started
    return {
        "point_read_single_shard": point,
        "leaderboard_scatter_gather": fanout,
        "concurrent_point_reads": {
            "clients": 16,
            "requests": len(latencies),
            "throughput_rps": round(len(latencies) / elapsed, 1),
            "p50_ms": round(statistics.median(latencies), 2),
            "p95_ms": round(latencies[int(0.95 * (len(latencies) - 1))], 2),
        },
    }


def rebalance_stats() -> dict:
    from app.database import meta_cursor

    with meta_cursor() as (_, db):
        db.execute(
            """SELECT job_id, COUNT(*) AS moves, SUM(rows_moved) AS rows_moved,
                      ROUND(AVG(write_pause_ms), 1) AS avg_pause_ms, ROUND(MAX(write_pause_ms), 1) AS max_pause_ms,
                      MIN(created_at) AS started
               FROM rebalance_log WHERE status = 'DONE' AND write_pause_ms IS NOT NULL
               GROUP BY job_id ORDER BY started DESC LIMIT 4"""
        )
        rows = db.fetchall()
    for row in rows:
        row["started"] = str(row["started"])
        row["rows_moved"] = int(row["rows_moved"] or 0)
    return {"jobs": rows}


def to_markdown(r: dict) -> str:
    out = ["# Cluster benchmark", "", f"Local docker cluster, {ITER} iterations per measurement.", "",
           "## Scatter-gather: serial vs parallel fan-out (3 shards)", "",
           "| Query | Serial p50 | Parallel p50 | Speed-up |", "|---|---|---|---|"]
    for row in r["fanout"]:
        out.append(f"| {row['query']} | {row['serial']['p50_ms']} ms | {row['parallel']['p50_ms']} ms | {row['speedup_p50']}x |")
    ro = r["replica_offload"]
    out += ["", "## Read replicas under primary load", "",
            f"{ro['query']} with {ro['background_load']}.", "",
            "| Routed to | p50 | p95 |", "|---|---|---|",
            f"| Shard primaries | {ro['primaries']['p50_ms']} ms | {ro['primaries']['p95_ms']} ms |",
            f"| Shard replicas | {ro['replicas']['p50_ms']} ms | {ro['replicas']['p95_ms']} ms |"]
    api = r["api"]
    c = api["concurrent_point_reads"]
    out += ["", "## API", "",
            f"* Point read (1 shard): p50 {api['point_read_single_shard']['p50_ms']} ms, p95 {api['point_read_single_shard']['p95_ms']} ms",
            f"* Leaderboard (scatter-gather, replicas): p50 {api['leaderboard_scatter_gather']['p50_ms']} ms",
            f"* {c['clients']} concurrent clients, {c['requests']} point reads: {c['throughput_rps']} req/s, p95 {c['p95_ms']} ms"]
    out += ["", "## Online rebalance", "", "| Job | Bucket moves | Rows moved | Avg write pause | Max write pause |", "|---|---|---|---|---|"]
    for j in r["rebalance"]["jobs"]:
        out.append(f"| {j['job_id']} | {j['moves']} | {j['rows_moved']} | {j['avg_pause_ms']} ms | {j['max_pause_ms']} ms |")
    return "\n".join(out) + "\n"


def main() -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    print("fan-out ...", flush=True)
    result = {"fanout": bench_fanout()}
    print("replica offload ...", flush=True)
    result["replica_offload"] = bench_replica_offload()
    print("api ...", flush=True)
    result["api"] = bench_api()
    result["rebalance"] = rebalance_stats()
    (RESULTS / "cluster_benchmark.json").write_text(json.dumps(result, indent=2, default=str))
    md = to_markdown(result)
    (RESULTS / "cluster_benchmark.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
