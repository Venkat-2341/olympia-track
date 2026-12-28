# Olympia Track: a Sports League Backend Sharded over 8 MySQL Servers

On one database server, routing, atomic writes and failover come for free. Spread the data over several servers and
each becomes a real problem. This project runs a sports-league app (members, teams, tournaments, equipment,
performance logs, medical records) on an **8-node MySQL cluster** you start with one command, and solves those
problems in the open: where a member's data lives, how a write spanning two servers stays correct, how the cluster
grows while people keep writing, and what happens when a server dies.

![Architecture: FastAPI routes each member to one of four shard servers; the primary holds the routing map](docs/images/architecture.svg)

- **Adding a server moves 25% of the data, not 75%.** Members hash into 48 fixed buckets and a map on the primary
  assigns buckets to shards, so growing from 3 to 4 shards moves exactly 12 buckets.
- **Rebalancing happens online with zero failed writes.** Scaling 3 → 4 → 3 shards while writers hammer the very
  buckets being moved: 285 writes acknowledged, 0 failed, 6,467 rows moved, consistency check clean.
- **A dead shard doesn't take the app down.** Stop a shard's server and reads continue from its replica, writes to
  it fail fast with 503, and the other shards don't notice. It recovers by itself when the server comes back.
- **A crash between two servers' commits is repaired automatically.** A saga log, a recovery worker and a
  consistency checker turn a half-finished write into a clean state, and the integration tests prove it.

## Demo

The admin's live cluster dashboard, caught mid-rebalance: bucket 42 is moving to shard-3 (orange), 6 of 12 moves are
done, and every node is healthy.

![Cluster dashboard during a rebalance: node health cards, the 48-bucket map and the event feed](docs/images/cluster-dashboard.png)

Under the dashboard is an ordinary league app with three roles. Admins manage everything. Coaches manage the players
on their own teams. Players see their own records. Every action is written to a tamper-evident audit log.

<table>
<tr>
<td width="50%"><img src="docs/images/portfolio.png" alt="A player's performance history and confidential medical records"></td>
<td width="50%"><img src="docs/images/leaderboard.png" alt="Global leaderboard merged from per-shard top-N lists"></td>
</tr>
<tr>
<td><sub>A player's history and confidential medical records, read from the one shard that owns them.</sub></td>
<td><sub>The leaderboard asks every shard's replica for its local top N and merges them.</sub></td>
</tr>
</table>

## How it works

**Routing: buckets and a map, not `MemberID % N`.** `bucket = MemberID % 48` never changes. The `shard_map` table on
the primary says which shard owns each bucket, and the API caches it for one second. Everything a member owns (profile,
team memberships, logs, records, equipment loans) lives on that member's shard, so a profile page needs one server.
Shared data (sports, teams, tournaments, events) stays on the primary, where joins and foreign keys still work.

![With plain modulo 75% of rows move when adding a 4th shard; with 48 buckets 25% move](docs/images/buckets.svg)

**Writes that span two servers are sagas.** MySQL can't commit one transaction across two servers, so a cross-server
write logs its intent first. It then commits the shard, and finally commits the primary rows and the saga's completion
together in one transaction. A crash can therefore leave only one kind of mess: an orphan row on the shard. The
recovery worker claims stale sagas with a compare-and-set update, so it can never race a slow request. It deletes a
row only if it really is an orphan.

![Sequence diagram of creating a member, with the crash point and recovery](docs/images/saga.svg)

**Every write pins its bucket.** A writer holds a shared lock (`FOR SHARE`) on its bucket's map row until it commits.
The rebalancer needs an exclusive lock on that row to move the bucket, so it waits for in-flight writes. New writes
then wait for the move and land on the new owner. Nothing can be written to the old copy after it was copied. Only that
one bucket pauses; the other 47 carry on.

![The six phases of moving one bucket: lock, copy, verify, flip, wait, delete](docs/images/bucket-move.svg)

**Failures are contained.**
- Every node sits behind its own circuit breaker: 3 failures open it and calls fail instantly with 503, after 5 s one
  probe is allowed through.
- A background monitor probes all 8 nodes every 2 s and reads replica lag.
- Reads fail over to a shard's replica when its primary is down. Analytics prefer replicas that are under 2 s behind.
- Writes never go to replicas.
- Each node has its own connection pool. A pool that sat idle pings its connections, and a node coming back gets its
  stale connections flushed.

**Trust, but verify.**
- **Reconciler:** compares what the primary believes (directory, locators, bucket map) with what every shard holds,
  reporting 7 kinds of drift and repairing the safe ones.
- **Audit log:** every audited action is appended to a SHA-256 hash chain. A group-commit writer keeps the chain linear
  under concurrency.
- **Tamper triggers:** generated on every table of every node, they record any write that didn't come through the API.

## Results

Measured on the local Docker cluster (one laptop). Reproduce with `python backend/benchmark/cluster_benchmark.py`; full
report in [backend/benchmark/results/cluster_benchmark.md](backend/benchmark/results/cluster_benchmark.md).

![Serial vs parallel scatter-gather latency for three queries](docs/images/fanout.svg)

| What | Result |
|---|---|
| Online rebalance 3 → 4 → 3 under writes to the moving buckets | **0 failed** of 285 acknowledged writes, 6,467 rows moved, reconcile clean |
| Write pause per bucket move | ~160 ms idle (copy + checksum + flip); up to 2.8 s with 4 writers on that bucket; other buckets unaffected |
| Data moved when adding a 4th node | **25%** (12 of 48 buckets) vs 75% with `MemberID % N` |
| Shard failover (`docker stop` a shard primary) | reads served by the replica; writes to that shard 503 in milliseconds; other shards unaffected |
| Audit log group commit | ~30 → 311 audited entries/s (32 threads), still synchronous and durable |
| API point read (audited, one shard) | p50 54 ms; one uvicorn worker on Docker Desktop tops out around 190 req/s even for a no-op endpoint |
| Tests | 8 unit + 14 live-cluster integration tests, plus race-condition, ACID, failure-injection and Locust suites |

**Where it falls short.** Parallel fan-out loses on a plain scan of every member (0.78×), because shipping all rows
costs more than the waiting it saves. Replicas didn't cut p95 latency here: all 8 nodes share one laptop's CPUs, so
they're there for isolation and failover, not speed. Everything runs on one machine, so network partitions and
replica promotion are out of scope; [ARCHITECTURE.md](backend/docs/ARCHITECTURE.md) lists the limits.

## Run it

Needs Docker Desktop. The first start builds the API image and seeds 20 demo members
plus 2,000 generated ones.

```bash
docker compose up -d --build              # 8 MySQL nodes, one-shot bootstrap, API on :8000
docker compose logs -f bootstrap          # replication, schema, seed, triggers
```

Open <http://127.0.0.1:8000/ui/login> and sign in.

| User | Password | Role |
|---|---|---|
| `vikram_admin` | `admin123` | Admin: sees the **Cluster** dashboard, audit log and tamper detection |
| `raj_coach` | `coach123` | Coach of teams 1, 2, 3 and 13 |
| `aarav_player` | `player123` | Player |

Things to try from the Cluster page or a terminal:

```bash
docker stop olympia-shard-1               # watch the breaker open and reads fail over
docker start olympia-shard-1              # breaker closes, pool is flushed
# "Scale out → 4 shards" on the dashboard moves 12 buckets while the app stays up

cd backend && pip install -r requirements.txt
python -m pytest tests/unit -q
python -m pytest tests/integration -v      # the saga crash test needs FAULT_INJECTION=1
python benchmark/cluster_benchmark.py

docker compose down                       # stop (add -v to wipe the data)
```

| Port | Node |
|---|---|
| 8000 | API, pages and dashboard (`/docs` for the API reference) |
| 3310 | primary: auth + metadata |
| 3307, 3308, 3309 | shard-0, 1, 2 |
| 3311 | shard-3, empty until a scale-out |
| 3317, 3318, 3319 | read replicas of shards 0, 1, 2 |
| 8081 | phpMyAdmin, optional: `docker compose --profile tools up -d` |

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) boots the full 8-node cluster on every push. It runs the
unit and integration tests, including a real rebalance and a real `docker stop`, and publishes the benchmark to the job
summary.

## Layout

| Path | Contents |
|---|---|
| [docker-compose.yml](docker-compose.yml) | the 8 MySQL nodes, bootstrap job and API |
| [backend/scripts/bootstrap_cluster.py](backend/scripts/bootstrap_cluster.py) | replication setup, schema, bucket-routed seeding, triggers |
| [backend/sql/cluster/](backend/sql/cluster) | primary and shard schemas |
| [backend/app/database.py](backend/app/database.py) | per-node pools, breaker-aware cursors, replica routing, health probes |
| [backend/app/services/topology.py](backend/app/services/topology.py) | bucket map cache and the write guard |
| [backend/app/services/sharding.py](backend/app/services/sharding.py) | point routing, parallel scatter-gather, ownership filtering |
| [backend/app/services/saga.py](backend/app/services/saga.py), [member_lifecycle.py](backend/app/services/member_lifecycle.py) | cross-server writes and their recovery |
| [backend/app/services/rebalancer.py](backend/app/services/rebalancer.py) | move planner and the online bucket mover |
| [backend/app/services/reconciler.py](backend/app/services/reconciler.py) | consistency checker and repairer |
| [backend/app/services/resilience.py](backend/app/services/resilience.py), [monitor.py](backend/app/services/monitor.py) | circuit breakers, metrics, health monitor |
| [backend/app/services/audit.py](backend/app/services/audit.py) | hash-chained audit log with group commit |
| [backend/app/routers/](backend/app/routers) | REST API: members, teams, events, equipment, …, cluster, analytics |
| [backend/app/ui/](backend/app/ui), [templates/](backend/app/templates) | server-rendered pages and the cluster dashboard |
| [backend/tests/](backend/tests) | unit and live-cluster integration tests |
| [backend/loadtest/](backend/loadtest), [benchmark/](backend/benchmark) | race, ACID, failure and Locust suites; benchmarks and results |
| [backend/docs/](backend/docs) | [architecture notes](backend/docs/ARCHITECTURE.md) and the [testing guide](backend/docs/TESTING.md) |

## Built with

FastAPI · MySQL 8 (GTID replication, row locks, triggers) · mysql-connector-python · PyJWT · bcrypt · slowapi ·
Jinja2 with the [Tabler](https://tabler.io) UI kit · Docker Compose · pytest · Locust · GitHub Actions
