# Olympia Track

A horizontally-sharded backend for a sports league management system — a
FastAPI + MySQL service that shards member-owned data across three databases,
authenticates with rotating JWTs, and ships with a tamper-evident audit log,
a zero-downtime monolith-to-shard migration tool, and a full ACID / race /
stress test suite.

Built as a deep dive into the problems you actually hit when you outgrow a
single database: request routing, cross-shard invariants, fan-out reads,
global ID allocation, and verifying correctness under concurrency.

## Highlights

- **Hash-based horizontal sharding.** Member-owned tables (`Member`,
  `TeamMember`, `PerformanceLog`, `MedicalRecord`, `EquipmentIssue`) are
  partitioned across three MySQL databases by `MemberID % 3`. Global
  coordination tables (`Tournament`, `Team`, `Equipment`, …) stay on a central
  metadata DB.
- **Shard-aware query router.** Single-member reads hit exactly one shard.
  Lookups by record ID (log / issue / record) resolve through **locator
  tables** on the metadata DB, then jump directly to the owning shard.
  Admin-scoped list endpoints fan out to every shard and merge results in the
  service layer.
- **Global ID allocation.** `MemberID`, `LogID`, `RecordID`, and `IssueID` are
  handed out from a centralized `id_counters` table so locators remain unique
  across the topology and shards never collide on `MAX(id)+1`.
- **Zero-downtime migration tool.** [`migrate_to_member_shards.py`](backend/sql/migrate_to_member_shards.py)
  copies a monolithic dataset into shards, populates locator / directory
  tables, and runs six verification passes (row counts, placement, uniqueness,
  locator integrity, directory sync, post-archive invariants) before archiving
  the legacy tables.
- **JWT auth with refresh rotation.** Separate short-lived access tokens and
  long-lived refresh tokens, per-session revocation via the `sessions` table,
  and automatic silent refresh via an HTTP middleware.
- **Role-based access control.** Admin / Coach / Player roles enforced at the
  dependency layer, with coach-scoped list endpoints resolving the managed
  member set before deciding which shards to query.
- **Tamper-evident audit log.** Every write produces a SHA-256 hash-chained
  audit entry (`prev_hash` → `entry_hash`) that can be re-verified end-to-end
  via [`verify_audit_chain()`](backend/app/services/audit.py).
- **DB-level tamper detection.** Triggers on every sharded table check an
  `@api_context` session variable and log out-of-band modifications to a
  `direct_modification_log` — so even a DBA poking the DB directly leaves a
  trail. The trigger SQL is generated programmatically from
  [`generate_tamper_triggers.py`](backend/sql/generate_tamper_triggers.py).
- **Full correctness & load test suite.** Dedicated tests for ACID
  (cross-DB atomicity, isolation, durability), race conditions, stress
  (Locust-driven ramp), and failure injection — plus a consistency verifier
  that cross-checks shard placement, uniqueness, and invariants against the
  metadata DB.
- **Before/after benchmarks.** Shard-aware SQL workloads run against both the
  monolithic baseline and the sharded topology, with generated reports and
  `EXPLAIN` traces under [`backend/benchmark/results/`](backend/benchmark/results/).

## Architecture

```
                          ┌──────────────────┐
                          │     FastAPI      │
                          │  app (routers)   │
                          └────────┬─────────┘
                                   │
                   ┌───────────────┴────────────────┐
                   │       shard query router       │
                   │  (compute_shard_id, locators,  │
                   │      fan-out & merge-sort)     │
                   └───┬────────────┬────────────┬──┘
                       │            │            │
             ┌─────────▼─┐    ┌─────▼─────┐    ┌─▼─────────┐
             │  shard 0  │    │  shard 1  │    │  shard 2  │
             │ Member,   │    │ Member,   │    │ Member,   │
             │ TeamMbr,  │    │ TeamMbr,  │    │ TeamMbr,  │
             │ PerfLog,  │    │ PerfLog,  │    │ PerfLog,  │
             │ MedRec,   │    │ MedRec,   │    │ MedRec,   │
             │ EqIssue   │    │ EqIssue   │    │ EqIssue   │
             └───────────┘    └───────────┘    └───────────┘
                       │            │            │
                       └──────┬─────┴─────┬──────┘
                              │           │
                        ┌─────▼───────────▼──────┐
                        │     olympia_track      │
                        │  (metadata + globals)  │
                        │  Sport, Venue, Team,   │
                        │  Tournament, Event,    │
                        │  Equipment, locators,  │
                        │  member_directory,     │
                        │  id_counters           │
                        └────────────────────────┘

                        ┌────────────────────────┐
                        │      olympia_auth      │
                        │  users, sessions,      │
                        │  audit_log (hash       │
                        │  chained)              │
                        └────────────────────────┘
```

Each shard has its own `mysql.connector` pool; the router picks the pool by
computing `MemberID % SHARD_COUNT` and hands back a cursor. Setting
`SHARD_DEBUG=true` surfaces routing decisions to the client via
`X-Shard-Target` / `X-Shard-Fanout` response headers — handy for watching the
router in action from curl.

See [backend/docs/ARCHITECTURE.md](backend/docs/ARCHITECTURE.md) for the full
design write-up (shard key choice, trade-offs, CAP notes, limitations).

## Tech Stack

- **API:** FastAPI, Uvicorn, Jinja2 (server-rendered admin UI)
- **Database:** MySQL 8 with `mysql-connector-python` connection pooling
- **Auth:** PyJWT, bcrypt, HTTP-only cookies with refresh rotation
- **Rate limiting:** slowapi
- **Load & correctness testing:** Locust, custom ACID / race / failure harnesses
- **Benchmarking:** Python + direct SQL with `EXPLAIN` capture

## Quick Start

```bash
# 1. install dependencies
pip install -r backend/requirements.txt

# 2. configure environment
cp backend/.env.example backend/.env
# edit backend/.env — set DB credentials, JWT_SECRET, API_CONTEXT_SECRET

# 3. bootstrap the sharded schema
cd backend
mysql -u root -p < sql/00_admin_prereqs.sql   # one-time admin setup
python sql/generate_tamper_triggers.py
mysql -u olympia_app -p < sql/01_core_tables.sql
mysql -u olympia_app -p < sql/02_project_tables.sql
mysql -u olympia_app -p < sql/03_seed_users.sql
mysql -u olympia_app -p < sql/04_tournament_registration.sql
mysql -u olympia_app -p < sql/05_indexes.sql
mysql -u olympia_app -p < sql/06_tamper_detection.sql

# 4. run the API
uvicorn app.main:app --reload --port 8000
```

Then:

```bash
curl http://127.0.0.1:8000/health
# { "olympia_auth": "ok", "olympia_track": "ok",
#   "olympia_track_shard_0": "ok", "olympia_track_shard_1": "ok",
#   "olympia_track_shard_2": "ok" }
```

Full walkthrough — migration from a monolith, demo requests showing shard
routing headers, benchmark pipeline, load tests — lives in
[backend/docs/TESTING.md](backend/docs/TESTING.md).

## Project Structure

```
.
├── Olympia.sql               # original monolithic schema (pre-sharding baseline)
├── README.md
└── backend/
    ├── app/
    │   ├── main.py           # FastAPI entrypoint + shard debug middleware
    │   ├── config.py         # shard topology, pool sizes, JWT config
    │   ├── database.py       # per-shard connection pools + cursor helpers
    │   ├── auth/             # JWT handler, refresh cookie middleware, deps
    │   ├── middleware/       # automatic refresh-token rotation
    │   ├── routers/          # REST endpoints (members, teams, events, …)
    │   ├── services/
    │   │   ├── sharding.py   # shard router, fan-out, locator lookups
    │   │   ├── audit.py      # hash-chained audit log + verifier
    │   │   ├── id_generation.py  # global ID allocator
    │   │   ├── rbac.py       # role-based access checks
    │   │   └── validation.py # input normalization & DB-error humanization
    │   └── ui/               # server-rendered admin dashboard
    ├── sql/
    │   ├── 01_core_tables.sql        # auth DB: users, sessions, audit_log
    │   ├── 02_project_tables.sql     # metadata + shard tables
    │   ├── 03_seed_users.sql
    │   ├── 04_tournament_registration.sql
    │   ├── 05_indexes.sql
    │   ├── 06_tamper_detection.sql   # generated — ~4.5k lines of triggers
    │   ├── generate_tamper_triggers.py
    │   └── migrate_to_member_shards.py   # monolith → shard migration + verify
    ├── benchmark/            # before/after shard-aware benchmarks + reports
    ├── loadtest/             # ACID, race, stress, failure suites + verifier
    │   ├── test_acid.py
    │   ├── test_race_conditions.py
    │   ├── test_stress.py
    │   ├── test_failure.py
    │   ├── verify.py         # cross-shard consistency verifier
    │   └── run_all.py        # runs every suite and writes a single report
    ├── docs/
    │   ├── ARCHITECTURE.md   # sharding design, trade-offs, CAP notes
    │   └── TESTING.md        # full bootstrap / migration / benchmark / load-test guide
    └── requirements.txt
```

## Selected Implementation Notes

- **Fan-out queries.** Admin-wide list endpoints iterate every shard pool,
  merge rows, and sort in the service layer. Coach-scoped list endpoints first
  resolve the set of managed `MemberID`s via a fan-out on the metadata `Team`
  table, then group those IDs by shard and query only the required subset —
  so a coach with members on two shards never touches the third.
- **Cross-DB atomicity.** Creating a member writes a `users` row
  (`olympia_auth`), a shard `Member` row, and a `member_directory` row
  (`olympia_track`). Because these live on distinct databases, the code
  coordinates them via ordering + rollback on the auth path; the
  [`test_atomicity_cross_db`](backend/loadtest/test_acid.py) test exercises
  the failure mode where a duplicate username must not leave an orphaned
  `Member` row.
- **Tamper-evident audit log.** Each `audit_log` row carries
  `prev_hash = SHA256(previous row)` and `entry_hash = SHA256(this row ||
  prev_hash)`, re-verifiable end-to-end by
  [`verify_audit_chain()`](backend/app/services/audit.py). Any direct DB edit
  by a DBA breaks the chain and is caught by the verifier.
- **DB-level tamper detection.** Every write from the API layer executes
  `SET @api_context = <shared secret>`. Table triggers check this variable on
  `INSERT` / `UPDATE` / `DELETE` — writes without the correct context are
  logged to `direct_modification_log` in `olympia_auth`. The trigger SQL is
  code-generated so adding a sharded table is a one-line change.
- **Connection pooling.** Each shard has its own pool sized from
  `DB_POOL_SIZE`, so a slow shard can't starve connections on the others.
- **Rate limiting.** `slowapi` protects auth endpoints from credential
  stuffing; the rest of the API runs without artificial throttling.

## Results

- Load tests run up to 200 concurrent users (ramp profile) — reports live in
  [backend/loadtest/results/](backend/loadtest/results/).
- Before/after benchmark reports with `EXPLAIN` traces under
  [backend/benchmark/results/](backend/benchmark/results/).
- `loadtest/run_all.py` produces a single summary report covering race
  conditions, ACID, failure injection, stress, and consistency checks.
