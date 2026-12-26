"""Pure-logic tests (no database): planner, circuit breaker, ownership SQL."""

from __future__ import annotations

import os
import time
from collections import Counter

os.environ.setdefault("API_CONTEXT_SECRET", "unit-test-secret")

import pytest  # noqa: E402

from app.services import rebalancer, topology  # noqa: E402
from app.services.resilience import CLOSED, HALF_OPEN, OPEN, CircuitBreaker  # noqa: E402


@pytest.fixture
def fake_map(monkeypatch):
    state = {"buckets": topology.default_assignment([0, 1, 2])}

    def snapshot(force=False):
        return {"buckets": dict(state["buckets"]), "virtual_buckets": 48}

    monkeypatch.setattr(topology.SHARD_MAP, "snapshot", snapshot)
    monkeypatch.setattr(topology.SHARD_MAP, "buckets_of", lambda s: sorted(b for b, o in state["buckets"].items() if o == s))
    return state


def test_initial_layout_matches_modulo_three():
    assignment = topology.default_assignment([0, 1, 2])
    for member_id in range(1, 5000):
        assert assignment[topology.bucket_of(member_id)] == member_id % 3


def test_scale_out_moves_only_a_quarter(fake_map):
    moves = rebalancer.plan_moves([0, 1, 2, 3])
    assert len(moves) == 12  # 48 / 4
    assert {m["target"] for m in moves} == {3}
    after = dict(fake_map["buckets"])
    for m in moves:
        after[m["bucket"]] = m["target"]
    assert Counter(after.values()) == {0: 12, 1: 12, 2: 12, 3: 12}


def test_drain_moves_only_drained_buckets(fake_map):
    for m in rebalancer.plan_moves([0, 1, 2, 3]):
        fake_map["buckets"][m["bucket"]] = m["target"]
    moves = rebalancer.plan_moves([0, 1, 2])
    assert all(m["source"] == 3 for m in moves) and len(moves) == 12


def test_balanced_plan_is_empty(fake_map):
    assert rebalancer.plan_moves([0, 1, 2]) == []


def test_plan_rejects_unknown_node(fake_map):
    with pytest.raises(ValueError):
        rebalancer.plan_moves([0, 1, 2, 99])


def test_owned_predicate(fake_map):
    from app.services.sharding import scoped_sql

    sql = scoped_sql("SELECT COUNT(*) FROM Member WHERE {OWNED:m.MemberID}", 1)
    assert "MOD(m.MemberID, 48) IN (1, 4, 7," in sql
    fake_map["buckets"] = {b: 0 for b in range(48)}
    assert scoped_sql("x WHERE {OWNED:MemberID}", 2) == "x WHERE 1 = 0"


def test_circuit_breaker_lifecycle():
    breaker = CircuitBreaker("n", threshold=2, reset_after=0.05)
    assert breaker.allow() and breaker.state == CLOSED
    breaker.record_failure("x")
    assert breaker.state == CLOSED
    breaker.record_failure("x")
    assert breaker.state == OPEN and not breaker.allow()
    time.sleep(0.2)
    assert breaker.state == HALF_OPEN
    assert breaker.allow()          # single probe
    assert not breaker.allow()      # second concurrent probe refused
    breaker.record_failure("still down")
    assert breaker.state == OPEN
    time.sleep(0.2)
    assert breaker.allow()
    breaker.record_success()
    assert breaker.state == CLOSED and breaker.trips == 2


def test_dead_connection_errors_count_as_connectivity():
    from mysql.connector import errors

    from app.database import is_connectivity_error

    # cursor() on a dropped socket: no server code, errno defaults to -1
    assert is_connectivity_error(errors.OperationalError("MySQL Connection not available."))
    assert is_connectivity_error(errors.InterfaceError(errno=2013))
    assert not is_connectivity_error(errors.ProgrammingError("syntax", errno=1064))
    assert not is_connectivity_error(errors.IntegrityError("dup", errno=1062))
