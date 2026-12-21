"""Sagas, audit-chain concurrency, tamper detection, online rebalancing, failover."""

from __future__ import annotations

import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import (
    docker_available,
    login,
    new_member_payload,
    primary_query,
    retrying,
    root_conn,
    SHARD_DB,
    SHARD_PORTS,
)


def test_saga_recovers_crash_between_shard_and_primary_commit(admin):
    armed = admin.post("/api/cluster/fault/create_member")
    if armed.status_code == 404:
        pytest.skip("API started without FAULT_INJECTION=1")

    payload = new_member_payload()
    crashed = admin.post("/api/members", json=payload)
    assert crashed.status_code == 500

    # The shard row was committed, the primary rows were not -> an orphan.
    drift = admin.post("/api/cluster/reconcile").json()
    assert drift["counts"]["orphan_members"] >= 1
    open_sagas = admin.get("/api/cluster/sagas").json()["open_or_failed"]
    assert any(s["status"] == "STARTED" and s["saga_type"] == "create_member" for s in open_sagas)

    recovered = admin.post("/api/cluster/sagas/recover", params={"older_than_seconds": 0}).json()
    assert recovered["compensated"] >= 1
    assert admin.post("/api/cluster/reconcile").json()["consistent"]


def test_audit_chain_stays_linear_under_concurrency(admin):
    """Regression for the forked-chain race (previous hash read without a lock)."""
    clients = [login("admin") for _ in range(4)]

    def burst(i: int) -> int:
        return clients[i % 4].get("/api/members/1").status_code

    with ThreadPoolExecutor(max_workers=16) as pool:
        codes = list(pool.map(burst, range(80)))
    assert codes.count(200) == 80
    assert admin.get("/admin/verify-audit").json()["data"]["intact"] is True


def test_direct_shard_write_is_detected(admin):
    conn = root_conn(SHARD_PORTS[1], SHARD_DB)
    try:
        cur = conn.cursor()
        cur.execute("UPDATE Member SET Age = Age WHERE MemberID = 1")  # no @api_context
    finally:
        conn.close()
    rows = admin.get("/api/cluster/tamper").json()["data"]
    assert any(r["node"] == "shard-1" and r["table_name"].endswith(".Member") and r["row_key"] == "1" for r in rows)

    # direct write on the primary is logged into the hash chain without breaking it
    primary_query("UPDATE olympia_track.Sport SET SportName = SportName WHERE SportID = 1")
    assert admin.get("/admin/verify-audit").json()["data"]["intact"] is True


def _wait_rebalance(admin, timeout: float = 300) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = admin.get("/api/cluster/rebalance").json()
        if not state["running"]:
            return state
        time.sleep(1)
    raise AssertionError("rebalance did not finish")


@pytest.mark.rebalance
def test_online_rebalance_under_write_load(admin):
    status = admin.get("/api/cluster/status").json()
    if not any(n["name"] == "shard-3" and n["probe"]["status"] == "ok" for n in status["nodes"]):
        pytest.skip("shard-3 not running")

    plan = admin.post("/api/cluster/rebalance", json={"target_shards": [0, 1, 2, 3], "dry_run": True}).json()["plan"]
    moving = {move["bucket"] for move in plan}
    buckets = status["shard_map"]["virtual_buckets"]
    players = [m["MemberID"] for m in admin.get("/api/members").json()["data"] if m["Role"] == "Player"]
    # writers deliberately target members whose buckets are about to move
    member_ids = [m for m in players if m % buckets in moving][:40] or players[:12]
    stop = threading.Event()
    results = {"ok": 0, "failed": [], "log_ids": []}
    lock = threading.Lock()

    def writer(index: int):
        client = login("admin")
        i = 0
        while not stop.is_set():
            member_id = member_ids[(index + i) % len(member_ids)]
            i += 1
            response = retrying(lambda: client.post("/api/performance-logs", json={
                "member_id": member_id, "sport_id": 1, "metric_name": "Rebalance Probe",
                "metric_value": i, "record_date": "2024-08-01",
            }))
            with lock:
                if response.status_code == 200:
                    results["ok"] += 1
                    results["log_ids"].append(response.json()["data"]["log_id"])
                else:
                    results["failed"].append((response.status_code, response.text[:200]))

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    try:
        started = admin.post("/api/cluster/rebalance", json={"target_shards": [0, 1, 2, 3]}).json()
        assert started["started"], started
        state = _wait_rebalance(admin)
    finally:
        stop.set()
        for t in threads:
            t.join()

    assert state["failed"] == 0, state
    assert results["failed"] == [], results["failed"][:5]
    journal = admin.get("/api/cluster/rebalance").json()["journal"]
    print(f"\nacknowledged writes during rebalance: {results['ok']}; rows moved (last 20 moves): "
          f"{sum(j['rows_moved'] or 0 for j in journal)}")
    assert results["ok"] > 0
    per_shard = admin.get("/api/cluster/status").json()["shard_map"]["buckets_per_shard"]
    assert sorted(len(v) for v in per_shard.values()) == [12, 12, 12, 12]

    # every write that was acknowledged is readable and its locator is correct
    for log_id in results["log_ids"]:
        assert admin.get(f"/api/performance-logs/{log_id}").status_code == 200
    assert admin.post("/api/cluster/reconcile").json()["consistent"]

    # scale back in
    assert admin.post("/api/cluster/rebalance", json={"target_shards": [0, 1, 2]}).json()["started"]
    assert _wait_rebalance(admin)["failed"] == 0
    assert admin.post("/api/cluster/reconcile").json()["consistent"]


@pytest.mark.failover
@pytest.mark.skipif(not docker_available(), reason="docker CLI not available")
def test_reads_fail_over_to_replica_and_writes_fail_fast(admin):
    route = admin.get("/api/cluster/route/1").json()
    container = f"olympia-shard-{route['shard_id']}"
    subprocess.run(["docker", "stop", "-t", "1", container], check=True, capture_output=True)
    try:
        read = admin.get("/api/members/1")
        assert read.status_code == 200, read.text  # served by the replica

        started = time.time()
        write = admin.put("/api/members/1", json={"age": 19})
        assert write.status_code == 503
        assert time.time() - started < 8, "writes to a dead shard must fail fast"

        # other shards are unaffected
        other = next(m for m in (2, 3, 4, 5) if admin.get(f"/api/cluster/route/{m}").json()["shard_id"] != route["shard_id"])
        assert admin.put(f"/api/members/{other}", json={"age": 20}).status_code == 200
    finally:
        subprocess.run(["docker", "start", container], check=True, capture_output=True)

    recovered = retrying(lambda: admin.put("/api/members/1", json={"age": 19}), attempts=60, delay=1)
    assert recovered.status_code == 200
