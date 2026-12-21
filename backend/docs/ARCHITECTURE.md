# Architecture

## Topology

```
                         FastAPI (routers, RBAC, audit)
                                     |
        +----------------------------+-----------------------------+
        |            shard router (services/sharding.py)           |
        |  bucket map cache · write guard · parallel scatter-gather |
        |  per-node pools + circuit breakers · replica read routing |
        +------+-------------+-------------+-------------+-----------+
               |             |             |             |
          primary :3310   shard-0 :3307  shard-1 :3308  shard-2 :3309   shard-3 :3311 (spare)
          auth DB          |             |             |
          metadata DB      replica :3317 replica :3318 replica :3319
          shard_map
          saga_log
```

| Node | Holds |
|---|---|
| primary | `olympia_auth` (users, sessions, hash-chained `audit_log`, `audit_chain_head`), `olympia_track` (global tables: Sport, Venue, Team, Tournament, Event, Equipment, ...; `member_directory`, three locator tables, `id_counters`, `shard_map`, `saga_log`, `rebalance_log`) |
| shard-N | `olympia_shard`: Member, TeamMember, PerformanceLog, MedicalRecord, EquipmentIssue for the buckets it owns, plus a local `direct_modification_log` |
| shard-N-replica | GTID async replica of shard-N (`super_read_only`) |

Every node is a separate `mysqld` (separate container, port, data volume, binlog). Nothing in the
code assumes two databases share a server, except auth + metadata, which deliberately share the
primary so that a member's login and directory row can commit in one local transaction.

## Shard key and placement

*Shard key*: `MemberID`. Every member-owned table carries it, so a member's whole portfolio
(profile, team memberships, logs, medical, equipment) lives on one shard and is read with
single-shard queries. FK `ON DELETE CASCADE` works because parent and children are co-located.

*Placement*: **directory sharding over fixed virtual buckets**.

```
bucket   = MemberID % 48          (fixed forever)
shard_id = shard_map[bucket]       (a row on the primary, changes on rebalance)
```

The original design used `MemberID % 3`. That makes adding a node a full reshuffle (with
`% 4`, about 75% of rows change shard). With 48 buckets, adding a 4th node moves exactly the
12 buckets assigned to it, which is 25% of the data. 48 divides by 2, 3, 4, 6, 8, 12 and 16, so
the initial layout (`bucket % 3`) is identical to the old `MemberID % 3` placement and most
cluster sizes split evenly.

The API caches the map in process (`SHARD_MAP_TTL_SECONDS`, default 1 s). Reads use the cache;
writes take a lock on the map row (below), so a stale cache can never route a write to the wrong
node.

## Write path: the bucket write guard

Every shard write runs inside `member_write_route(member_id)`:

```sql
-- primary, held for the duration of the shard write
SELECT shard_id FROM shard_map WHERE bucket_id = ? FOR SHARE;
```

The rebalancer takes `FOR UPDATE` on the same row while it moves that bucket. So:

* in-flight writes to the bucket finish before its copy starts,
* new writes to that bucket wait (`BUCKET_LOCK_WAIT_SECONDS`, then HTTP 503 + `Retry-After`),
* after the flip commits, the waiting writers read the **new** owner from the row they lock.

Writes to the other 47 buckets are never blocked. Broadcast writes like
`UPDATE TeamMember ... WHERE TeamID = ?` sent to every shard were rewritten as per-member writes,
because a broadcast can land on a bucket's old owner after the copy and be silently lost.

## Online rebalancing (`services/rebalancer.py`)

`POST /api/cluster/rebalance {"target_shards": [0,1,2,3]}`

1. **Plan**: minimal movement. Each target gets `48 / n` buckets; buckets stay where they are
   unless their owner is over quota or being drained.
2. **Per bucket:**
   1. `SELECT ... FOR UPDATE` on the map row (pauses writes to this bucket only)
   2. copy the bucket's rows source → target, parents before children, in one target transaction
   3. verify `COUNT(*)` and `SUM(CRC32(row))` per table on both sides
   4. in the locked primary transaction (READ COMMITTED), repoint `member_directory` + 3 locator
      tables **by explicit member ids**, bump `version`, set `shard_map.shard_id = target`, then
      COMMIT (atomic flip). An earlier version used `WHERE MOD(member_id, 48) = ?`; that predicate
      can't use an index, so InnoDB X-locked every row of those tables and stalled writers in all
      buckets until the flip committed.
   5. after a grace period longer than the map-cache TTL, delete the bucket from the source
3. Each move is journaled in `rebalance_log`, including the measured write pause. A failed move
   deletes the partial target copy and leaves the bucket on its source.

**Fan-out correctness during a move.** Between steps 2 and 5 a bucket's rows exist on two nodes.
Scatter-gather therefore only counts rows from buckets each shard currently owns: row results
are filtered by bucket owner, and aggregates use an `{OWNED:col}` token that expands to
`MOD(col, 48) IN (<owned buckets>)`.

## Cross-server writes: sagas (`services/saga.py`)

MySQL cannot commit one transaction across two servers without XA. Creating a member writes the
shard (Member) and the primary (users + member_directory). The pattern:

1. `saga_log` row `STARTED` with the payload (durable intent)
2. under the bucket guard, run the shard INSERT **and** the primary INSERTs (no commit yet, so
   UNIQUE checks such as the global email/username fire before anything is durable)
3. commit the shard, then commit the primary together with
   `UPDATE saga_log SET status='COMPLETED' WHERE saga_id=? AND status='STARTED'`

If the process dies between the two commits, the shard row is an orphan and the saga stays
`STARTED`. The recovery worker claims stale sagas with the same compare-and-set
(`STARTED → COMPENSATING`). The request and the worker can never both win, because whoever flips
the status first owns the outcome. Compensation deletes the shard row **only if it is still an
orphan** (no directory/locator row), so a failed create with a duplicate requested id can never
delete the member that already owns that id (covered by a regression test).

Deletes use **forward recovery**: every step is idempotent, so a crashed delete is simply re-run.

`FAULT_INJECTION=1` + `POST /api/cluster/fault/create_member` simulates a crash exactly between
the two commits. The integration test then verifies drift, recovery and a clean reconcile.

## Read path, replicas and failover

* Point reads go to the owning shard's primary (read-your-writes).
* Fan-out analytics (`/api/analytics/*`, dashboard counts) set `prefer_replica=True`. They use the
  replica when its breaker is closed and `Seconds_Behind_Source <= MAX_REPLICA_LAG_SECONDS`.
* If a shard primary is unreachable, any read fails over to its replica (stale but available).
  Writes never fail over: they return 503 within the connect timeout, and the other shards are
  unaffected.

## Resilience (`services/resilience.py`, `services/monitor.py`)

* One circuit breaker per node (primary, each shard, each replica): CLOSED → OPEN after 3
  connectivity failures → HALF_OPEN after 5 s → a probe closes it again.
* A background monitor probes every node every 2 s (latency, replica lag, replication threads)
  and runs the saga recovery pass every 10 s.
* Custom blocking connection pool per node (`NodePool`): lazily grown, waits instead of failing
  when empty, sized above request concurrency × nesting depth, and resets the session on return.

## Global IDs

`MemberID`, `LogID`, `RecordID`, `IssueID` come from `id_counters` on the primary, allocated in
their own short transaction so the counter row is never locked across a remote shard write.

## Integrity

* **Audit log**: SHA-256 hash chain (`prev_hash` → `entry_hash`). Writers serialise on
  `audit_chain_head ... FOR UPDATE`, so the chain stays linear across threads, processes and
  hosts.
* **Tamper detection**: generated triggers on every table compare `@api_context` with a secret
  the API sets per connection. On the primary, non-API writes are appended to the hash chain as
  `UNAUTHORIZED` (taking the same head lock). On shards, they go to a local log that the API
  merges across nodes (`GET /api/cluster/tamper`).
* **Reconciler** (`POST /api/cluster/reconcile[?repair=true]`): cross-checks the primary's
  directory and locators against actual shard contents. It reports misplaced rows, orphans,
  missing rows, and stale or dangling locators, and repairs the safe cases.

## CAP notes

* The primary is the coordination point (map, directory, locators, auth). Losing it stops writes
  and logins. Shard reads that do not need the directory keep working. Making the primary
  highly available (semi-sync replica + promotion, or Group Replication) is the next step.
* Losing a shard primary: that shard's reads continue from its replica (AP for reads), and its
  writes are refused (CP for writes). The other shards are unaffected.
* Replicas are asynchronous: analytics may lag by up to `MAX_REPLICA_LAG_SECONDS`, which is why
  point reads stay on primaries.

## Limitations / future work

* Replica promotion is manual (reads fail over automatically; writes do not).
* The rebalancer copies a bucket while holding its write lock: about 150 ms per bucket idle,
  0.5 to 2.8 s while four writers continuously target that same bucket (the mover shares the API
  process and its GIL, on one laptop). For larger buckets you would run the mover as its own
  worker, bulk-copy first, and lock only for a binlog/CDC catch-up.
* Cross-shard queries are scatter-gather with in-memory merge. There is no distributed query
  planner.
