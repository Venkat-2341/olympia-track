# Running and testing

## 1. Start the cluster

```bash
docker compose up -d --build          # 8 MySQL nodes + one-shot bootstrap + API
docker compose logs -f bootstrap      # replication setup, schema, seed (2,000 synthetic members)
```

* API + Swagger: http://127.0.0.1:8000/docs
* UI: http://127.0.0.1:8000/ui/login, then **Cluster** in the sidebar for the live dashboard
* phpMyAdmin (optional): `docker compose --profile tools up -d phpmyadmin`, then http://127.0.0.1:8081

Seed logins: `vikram_admin / admin123`, `raj_coach / coach123`, `aarav_player / player123`,
every other seeded user `/ password123`.

Reset everything: `docker compose down -v`.
Smaller dataset: `SYNTHETIC_MEMBERS=0 docker compose up -d --build`.

## 2. Integration tests (live cluster)

```bash
cd backend
pip install -r requirements.txt
FAULT_INJECTION=1 docker compose up -d api      # enables the saga crash test
python -m pytest tests/integration -v
python -m pytest tests/integration -m "not rebalance and not failover"   # fast subset (~15 s)
```

| Test | What it proves |
|---|---|
| `test_every_member_lives_on_its_routed_shard` | physical placement on every node matches the bucket map and the directory |
| `test_member_lifecycle_spans_three_databases` | create/update/delete touches shard + auth + metadata consistently, children cascade |
| `test_duplicate_email_is_rejected_globally_without_side_effects` | global uniqueness across shards, nothing half-written |
| `test_requested_duplicate_id_never_deletes_existing_member` | saga compensation only removes orphans |
| `test_scatter_gather_leaderboard_matches_brute_force` | per-shard top-N merge equals a brute-force global answer |
| `test_saga_recovers_crash_between_shard_and_primary_commit` | injected crash → orphan detected → recovery compensates → consistent |
| `test_audit_chain_stays_linear_under_concurrency` | 80 concurrent audited requests, chain verifies |
| `test_direct_shard_write_is_detected` | non-API writes on a shard or the primary are logged; chain stays valid |
| `test_online_rebalance_under_write_load` | 3 → 4 → 3 shards while 4 writers target the moving buckets: zero failed writes, every acknowledged write readable, reconcile clean |
| `test_reads_fail_over_to_replica_and_writes_fail_fast` | `docker stop` a shard: reads served by the replica, writes 503 in < 8 s, other shards fine, recovery after restart |

## 3. Load / failure suite

```bash
cd backend && cp .env.example .env
cd loadtest && python run_all.py      # race conditions, ACID, failure injection, Locust stress, verification
```

The harness starts its own API on port 8001 against the same cluster. Reports go to
`loadtest/results/`.

## 4. Benchmarks

```bash
cd backend && python benchmark/cluster_benchmark.py
```

Serial vs parallel fan-out, primary vs replica reads under load, API latency/throughput, and
rebalance write-pause statistics. Writes `benchmark/results/cluster_benchmark.md`.
`benchmark/benchmark.py` is the single-server index benchmark (with/without secondary indexes).

## 5. Things to try by hand

```bash
# routing explanation
curl -b c -c c -X POST localhost:8000/auth/login -H 'content-type: application/json' \
     -d '{"username":"vikram_admin","password":"admin123"}'
curl -b c localhost:8000/api/cluster/route/1042

# scale out online (watch the bucket grid on /ui/cluster)
curl -b c -X POST localhost:8000/api/cluster/rebalance -H 'content-type: application/json' \
     -d '{"target_shards":[0,1,2,3]}'

# kill a shard: reads keep working from its replica
docker stop olympia-shard-1 && curl -b c localhost:8000/api/members/1
docker start olympia-shard-1

# tamper: write behind the API's back, then look at /ui/admin/direct-modifications
docker exec olympia-shard-0 mysql -uroot -prootpw olympia_shard -e "UPDATE Member SET Age=99 WHERE MemberID=3"
```
