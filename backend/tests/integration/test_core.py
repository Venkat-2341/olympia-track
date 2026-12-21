"""Routing, CRUD across servers, RBAC, consistency."""

from __future__ import annotations

from conftest import new_member_payload, primary_query, shard_query


def test_health_all_nodes_up():
    import httpx
    from conftest import API_URL

    body = httpx.get(f"{API_URL}/health", timeout=30).json()
    assert body["status"] == "ok", body
    assert {"primary", "shard-0", "shard-1", "shard-2", "shard-0-replica"} <= set(body["nodes"])


def test_every_member_lives_on_its_routed_shard(admin):
    status = admin.get("/api/cluster/status").json()
    owner = {int(b): s for b, s in status["shard_map"]["buckets"].items()}
    buckets = status["shard_map"]["virtual_buckets"]
    seen = {}
    for shard_id in sorted(set(owner.values())):
        for row in shard_query(shard_id, "SELECT MemberID FROM Member"):
            member_id = row["MemberID"]
            assert member_id not in seen, f"member {member_id} on shards {seen[member_id]} and {shard_id}"
            seen[member_id] = shard_id
            assert owner[member_id % buckets] == shard_id
    directory = primary_query("SELECT member_id, shard_id FROM olympia_track.member_directory")
    assert {r["member_id"] for r in directory} == set(seen)
    for row in directory:
        assert seen[row["member_id"]] == row["shard_id"]


def test_route_explain_matches_debug_header(admin):
    route = admin.get("/api/cluster/route/7").json()
    response = admin.get("/api/members/7")
    assert response.status_code == 200
    assert response.headers["x-shard-target"] == str(route["shard_id"])


def test_member_lifecycle_spans_three_databases(admin):
    payload = new_member_payload()
    created = admin.post("/api/members", json=payload)
    assert created.status_code == 200, created.text
    member_id = created.json()["data"]["member_id"]
    shard_id = int(created.headers["x-shard-target"])

    assert shard_query(shard_id, "SELECT Email FROM Member WHERE MemberID = %s", (member_id,))[0]["Email"] == payload["email"]
    assert primary_query("SELECT shard_id FROM olympia_track.member_directory WHERE member_id = %s", (member_id,))[0]["shard_id"] == shard_id
    assert primary_query("SELECT username FROM olympia_auth.users WHERE member_id = %s", (member_id,))[0]["username"] == payload["username"]

    log = admin.post("/api/performance-logs", json={
        "member_id": member_id, "sport_id": 1, "metric_name": "100m Time (s)",
        "metric_value": 11.4, "record_date": "2024-07-01",
    })
    assert log.status_code == 200, log.text
    log_id = log.json()["data"]["log_id"]
    assert primary_query("SELECT shard_id FROM olympia_track.performance_log_locator WHERE log_id = %s", (log_id,))[0]["shard_id"] == shard_id
    assert admin.get(f"/api/performance-logs/{log_id}").json()["data"]["MemberID"] == member_id

    assert admin.put(f"/api/members/{member_id}", json={"age": 30}).status_code == 200
    assert shard_query(shard_id, "SELECT Age FROM Member WHERE MemberID = %s", (member_id,))[0]["Age"] == 30

    assert admin.delete(f"/api/members/{member_id}").status_code == 200
    assert shard_query(shard_id, "SELECT 1 FROM Member WHERE MemberID = %s", (member_id,)) == []
    assert shard_query(shard_id, "SELECT 1 FROM PerformanceLog WHERE LogID = %s", (log_id,)) == []
    assert primary_query("SELECT 1 FROM olympia_track.performance_log_locator WHERE log_id = %s", (log_id,)) == []
    assert primary_query("SELECT 1 FROM olympia_auth.users WHERE member_id = %s", (member_id,)) == []


def test_duplicate_email_is_rejected_globally_without_side_effects(admin):
    first = new_member_payload()
    created = admin.post("/api/members", json=first)
    assert created.status_code == 200
    member_id = created.json()["data"]["member_id"]

    clash = new_member_payload()
    clash["email"] = first["email"]  # likely lands on a different shard: only the directory can catch it
    rejected = admin.post("/api/members", json=clash)
    assert rejected.status_code == 400
    assert primary_query("SELECT 1 FROM olympia_auth.users WHERE username = %s", (clash["username"],)) == []
    admin.delete(f"/api/members/{member_id}")


def test_requested_duplicate_id_never_deletes_existing_member(admin):
    """Regression: a failed create with an explicit, already-used member_id
    must not compensate (delete) the member that already owns that id."""
    payload = new_member_payload()
    payload["member_id"] = 7
    assert admin.post("/api/members", json=payload).status_code == 400
    assert admin.get("/api/members/7").status_code == 200


def test_rbac(player, coach):
    assert player.get("/api/members/2").status_code == 403
    assert player.get("/api/members/1").status_code == 200
    assert player.post("/api/members", json=new_member_payload()).status_code == 403
    assert coach.get("/api/cluster/status").status_code == 403
    assert player.get("/api/analytics/summary").status_code == 200


def test_scatter_gather_leaderboard_matches_brute_force(admin):
    metric = "100m Time (s)"
    board = admin.get("/api/analytics/leaderboard", params={"metric": metric, "limit": 5}).json()
    best: dict[int, float] = {}
    for shard_id in board["shards_queried"]:
        for row in shard_query(shard_id, "SELECT MemberID, MetricValue FROM PerformanceLog WHERE MetricName = %s", (metric,)):
            best[row["MemberID"]] = min(best.get(row["MemberID"], 1e9), float(row["MetricValue"]))
    expected = sorted(best.items(), key=lambda kv: (kv[1], kv[0]))[:5]
    assert [(r["MemberID"], r["best"]) for r in board["data"]] == expected


def test_cluster_is_consistent(admin):
    result = admin.post("/api/cluster/reconcile").json()
    assert result["consistent"], result["counts"]
