# Olympia Track

A horizontally sharded backend for a sports-league management system: FastAPI on an
**8-node MySQL cluster** (primary, 4 shard nodes, 3 GTID read replicas) that you start with one
command. Data lives on separate servers, so everything that makes distributed databases hard had
to be solved for real: routing, cross-server atomicity, online resharding, replica lag, node
failure, and proving the data is still consistent afterwards.

```bash
docker compose up -d --build      # cluster + bootstrap + API on :8000
open http://127.0.0.1:8000/ui/login   # vikram_admin / admin123  ->  Cluster
```

## Highlights

- **Directory sharding over 48 virtual buckets.** `bucket = MemberID % 48`; a `shard_map` table
  on the primary assigns buckets to nodes. Going from 3 to 4 shards moves exactly 25% of the data
  instead of reshuffling about 75% as `MemberID % N` would. The initial layout matches the original
  `MemberID % 3`.
- **Online rebalancing with zero failed writes.** Buckets move one at a time: lock the bucket's
  map row, copy, verify with per-table checksums, then atomically flip the map and all locators. A
  write guard (`FOR SHARE` on the map row) means writes to a moving bucket wait briefly and land
  on the new owner, while the other 47 buckets are never blocked. Tested by scaling 3 → 4 → 3
  shards while concurrent writers target exactly the buckets being moved.
- **Sagas for cross-server writes.** Member and child-record creation span a shard and the
  primary. Intent is logged first; the primary commit and saga completion are one transaction.
  A recovery worker uses compare-and-set claiming so it can never race a slow request.
  Compensation only deletes true orphans. Crash recovery is tested with fault injection between
  the two commits.
- **Read replicas and failover.** Each shard has a GTID async replica. Analytics fan-out reads
  go to replicas when lag ≤ 2 s. If a shard primary dies, its reads fail over to the replica,
  writes fail fast with 503, and the other shards are unaffected.
- **Per-node circuit breakers and health monitor.** CLOSED/OPEN/HALF_OPEN breakers in front of
  every node, a background prober (latency, replica lag, replication threads), and a custom
  blocking connection pool.
- **Parallel scatter-gather.** Cross-shard queries run concurrently and merge in the service
  layer, for example a global leaderboard built from per-shard top-N. Ownership filtering keeps
  aggregates exact even while a bucket temporarily exists on two nodes.
- **Anti-entropy reconciler.** Cross-checks the primary's directory and locators against what
  every shard actually holds (misplaced, orphan, missing, stale, dangling) and repairs the safe
  cases.
- **Tamper-evident audit trail.** SHA-256 hash-chained audit log, made safe under concurrency
  (chain-head row lock). Generated triggers on every table catch writes that bypass the API, on
  the primary and on every shard.
- **Live cluster dashboard** (`/ui/cluster`): node health, circuit states, replica lag, p95 per
  node, the 48-bucket map animating during a rebalance, per-shard row counts, routing counters
  and an event feed.
- **CI**: GitHub Actions boots the full 8-node cluster, runs the integration suite (including
  rebalance and failover) and publishes the benchmark to the job summary.

## Architecture

```
                      FastAPI  (RBAC · JWT refresh rotation · audit)
                                         |
            shard router: bucket map · write guard · scatter-gather · sagas
            per-node pools + circuit breakers · replica routing · monitor
                                         |
   +----------------+-----------+-----------+-----------+------------------+
   |                |           |           |           |                  |
 primary :3310   shard-0      shard-1     shard-2     shard-3 :3311
 auth + metadata  :3307        :3308       :3309      (spare, receives buckets
 shard_map           |            |           |         on scale-out)
 saga_log       replica:3317 replica:3318 replica:3319
```

Details: [backend/docs/ARCHITECTURE.md](backend/docs/ARCHITECTURE.md) covers the write guard,
the rebalance protocol, the saga state machine, failover semantics, CAP notes and limitations.

## Results

Measured on the local docker cluster (laptop). Reproduce with
`python backend/benchmark/cluster_benchmark.py`. Full report:
[backend/benchmark/results/cluster_benchmark.md](backend/benchmark/results/cluster_benchmark.md).

| What | Result |
|---|---|
| Online rebalance 3 → 4 → 3 shards under concurrent writes to the moving buckets | **0 failed** of 285 acknowledged writes, 6,467 rows moved, reconcile clean |
| Write pause per bucket move | ~160 ms idle (copy + checksum verify + flip); up to 2.8 s with 4 writers hammering that bucket; other buckets unaffected |
| Data moved when adding a 4th node | 25% (12 of 48 buckets) vs 75% with `MemberID % N` |
| Fan-out: list all members (JOIN-free scan) | serial p50 44.77 ms → parallel 57.74 ms (**0.78×**) |
| Fan-out: per-member best metric (GROUP BY) | serial p50 67.59 ms → parallel 46.47 ms (**1.45×**) |
| Fan-out: active equipment totals (aggregate) | serial p50 37.31 ms → parallel 15.87 ms (**2.35×**) |
| Analytics fan-out with shard primaries CPU-loaded | p95 120.32 ms on primaries vs 153.75 ms on replicas: no latency win on one laptop, because every node shares the same CPUs; replicas are there for isolation and failover |
| Shard failover (`docker stop` a shard primary) | reads keep working from the replica; writes to that shard 503 fast; other shards unaffected |
| Audit log group commit | ~30 → 311 audited entries/s (32 threads), still synchronous and durable |
| API point read (audited, one shard) | p50 53.99 ms. Raw throughput was not the focus: one uvicorn worker on Docker Desktop tops out around 190 req/s even for a no-op endpoint |
| Tests | 21 passing: 7 unit + 14 live-cluster integration, plus the original race/ACID/failure suite |

## Bugs found and fixed

| Bug | Impact | Fix |
|---|---|---|
| Audit hash chain read the previous hash without a lock (a `threading.Lock` only covered one process, and the row committed after the lock was released) | concurrent requests forked the chain, so `verify-audit` reported tampering that never happened | per-entry transaction serialised on an `audit_chain_head` row lock; regression test with 80 concurrent requests |
| Cross-server member create/delete used ordered writes with best-effort cleanup | a crash between servers left orphan rows or half-deleted members | sagas with durable intent, atomic completion, recovery worker, orphan-only compensation |
| `id_counters` row locked `FOR UPDATE` inside the request transaction, held across the remote shard write | every insert of an entity serialised for the whole request | ID allocated in its own short transaction |
| mysql-connector pools: hard cap of 32, raise immediately when empty, eager connect | "pool exhausted" errors at about 16 concurrent requests (nested connection use); API could not boot with a shard down | blocking, lazily grown `NodePool` sized for concurrency × nesting depth |
| `get_current_user` was `async def` but ran blocking MySQL queries | token refresh stalled the event loop for every request | sync dependency, run in the threadpool; same fix for three async UI handlers |
| Broadcast writes (`UPDATE TeamMember ... WHERE TeamID=?` on every shard) | unsafe with any data movement (lost updates) | per-member routed writes through the write guard |
| Failed-login audit entries written in the request transaction | rolled back together with the 401, so brute-force attempts left no trace | audit entries commit independently |
| DB dependencies were sync `yield` generators; FastAPI 0.110 skips their teardown when a client disconnects (`CancelledError` is not an `Exception`) | connection leaked with an open transaction, holding metadata locks (found when a DDL hung after the spike load test) | async dependencies whose cleanup runs in a shielded cancel scope |
| Every request appends to the audit chain under a global lock with one fsync each (after fixing the race) | API capped at about 30 audited requests/s | group-commit audit writer: concurrent entries share one transaction and one fsync; callers still wait for durability (311 entries/s with 32 threads) |
| Shard tamper triggers wrote to the auth DB by name | only worked when all DBs shared one server | per-node logs merged by the API |
| Availability errors mapped to HTTP 400 | clients could not tell "bad input" from "retry later" | 503 + `Retry-After` for node-down / bucket-moving |
| Unauthenticated shard demo page could insert members; course DB host and credentials committed | security | removed; secrets come from env |

## Tech stack

FastAPI · MySQL 8 (GTID replication, triggers, row locks) · mysql-connector-python · PyJWT ·
bcrypt · slowapi · Jinja2/Tabler UI · Docker Compose · pytest · Locust · GitHub Actions

## Project layout

```
docker-compose.yml                 8 MySQL nodes + bootstrap + API (+ phpMyAdmin profile)
.github/workflows/ci.yml           boots the cluster, runs integration tests + benchmark
backend/
  app/
    config.py                      topology (nodes, replicas, buckets) and tuning knobs
    database.py                    NodePool, circuit-breaker aware cursors, replica routing
    services/
      topology.py                  bucket map cache + write guard
      sharding.py                  router, parallel scatter-gather, ownership filtering
      rebalancer.py                online bucket mover
      saga.py, member_lifecycle.py cross-server write sagas + recovery
      reconciler.py                anti-entropy checker / repairer
      resilience.py, monitor.py    circuit breakers, metrics, health prober
      audit.py                     hash-chained audit log
    routers/                       REST API (members, teams, events, ... cluster, analytics)
    templates/cluster/             live cluster dashboard, leaderboard
  scripts/bootstrap_cluster.py     replication setup, schema, bucket-routed seeding, triggers
  sql/cluster/                     primary + shard schemas
  sql/legacy/                      original single-server schema + monolith→shards migration tool
  tests/integration/               live-cluster tests (routing, sagas, rebalance, failover, ...)
  loadtest/                        race / ACID / failure / Locust stress suite
  benchmark/                       cluster benchmark + original index benchmark
```

## Running

See [backend/docs/TESTING.md](backend/docs/TESTING.md) for the full guide.

```bash
docker compose up -d --build
cd backend && pip install -r requirements.txt
python -m pytest tests/integration -v            # needs FAULT_INJECTION=1 for the saga crash test
python benchmark/cluster_benchmark.py
```
