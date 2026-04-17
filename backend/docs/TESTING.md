# Testing Guide

All commands assume the repository root as the working directory, unless stated
otherwise.

## Prerequisites

- MySQL 8+ is running and reachable with the credentials in `backend/.env`
  (copy `backend/.env.example` to get started).
- Python dependencies are installed:

  ```bash
  pip install -r backend/requirements.txt
  ```

- `backend/.env` defines the shard topology:

  ```env
  AUTH_DB_NAME=olympia_auth
  TRACK_META_DB=olympia_track
  TRACK_LEGACY_DB=olympia_track_legacy
  TRACK_SHARD_DBS=olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2
  SHARD_PORTS=3306,3306,3306
  SHARD_COUNT=3
  SHARD_DEBUG=false
  ```

- For the IITGN multi-instance topology, use:

  ```env
  AUTH_DB_NAME=Stava
  TEAM_DB=Stava
  TRACK_META_DB=Stava
  TRACK_SHARD_DBS=Stava,Stava,Stava
  SHARD_PORTS=3307,3308,3309
  SHARD_COUNT=3
  ```

## Fresh Bootstrap

Creates a clean, post-cutover sharded dataset.

```bash
cd backend
python sql/generate_tamper_triggers.py
mysql -u olympia_app -proot < sql/01_core_tables.sql
mysql -u olympia_app -proot < sql/02_project_tables.sql
mysql -u olympia_app -proot < sql/03_seed_users.sql
mysql -u olympia_app -proot < sql/04_tournament_registration.sql
mysql -u olympia_app -proot < sql/05_indexes.sql
mysql -u olympia_app -proot < sql/06_tamper_detection.sql
```

Databases created:

- `olympia_auth`
- `olympia_track` (global / metadata)
- `olympia_track_shard_0`
- `olympia_track_shard_1`
- `olympia_track_shard_2`

`olympia_track_legacy` is only required for full archive cutover (without
`--skip-archive`).

## Migration And Cutover

Use this path when starting from an older monolithic `olympia_track` that still
contains runtime `Member`, `TeamMember`, `PerformanceLog`, `MedicalRecord`, and
`EquipmentIssue` tables.

Do not run migration immediately after Fresh Bootstrap above. Fresh Bootstrap
already creates post-cutover shard tables and leaves no monolithic source
tables to copy.

Preview copy + verification without archiving:

```bash
cd backend
python sql/migrate_to_member_shards.py --reset-targets --skip-archive
```

Full migration with archive cutover:

```bash
python sql/migrate_to_member_shards.py --reset-targets
```

Verification-only run after a copy step:

```bash
python sql/migrate_to_member_shards.py --verify-only
```

The migration script verifies:

- Source row count equals combined shard count.
- Every member-owned row is in exactly one shard.
- Shard placement matches `MemberID % 3`.
- `member_directory` matches shard `Member` rows.
- Locator tables point to existing shard rows.
- After archive, no sharded runtime table remains visible in `olympia_track`.

## Run The API

`benchmark.py` reads `TEST_BASE_URL` from `backend/.env` (default in this repo:
`http://127.0.0.1:8001`). Run the API on the same port.

```bash
cd backend
uvicorn app.main:app --reload --port 8001
```

Quick health check:

```bash
curl http://127.0.0.1:8001/health
```

With `SHARD_DEBUG=true`, single-shard routes emit `X-Shard-Target` and fan-out
routes emit `X-Shard-Fanout`.

## Demo Queries

Direct-routed query (single shard):

```bash
curl -i --cookie "access_token=<token>; refresh_token=<token>" \
  http://127.0.0.1:8001/api/members/1
```

- Data comes from one shard only.
- Response includes `X-Shard-Target: 1` when `SHARD_DEBUG=true`.

Fan-out query (all shards):

```bash
curl -i --cookie "access_token=<token>; refresh_token=<token>" \
  http://127.0.0.1:8001/api/performance-logs
```

- Admin requests merge rows from every member shard.
- Response includes `X-Shard-Fanout: 0,1,2` when `SHARD_DEBUG=true`.

## Benchmarking

Run the benchmark pipeline from the `backend/benchmark` directory.

Before/after benchmark with shard-aware SQL workloads:

```bash
cd backend/benchmark
python benchmark.py --mode before --n 30
python benchmark.py --slowest --top 5
python benchmark.py --mode after --n 30 --top 5
python benchmark.py --report
```

Shell pipeline on Unix-like environments:

```bash
cd backend/benchmark
bash run_benchmark.sh 30
```

Outputs:

- `backend/benchmark/results/before.json`
- `backend/benchmark/results/after.json`
- `backend/benchmark/results/before_explain.txt`
- `backend/benchmark/results/after_explain.txt`
- `backend/benchmark/results/report.md`

The benchmark uses:

- `member_directory` for sample member IDs
- direct shard SQL for member-keyed workloads
- fan-out shard workloads for admin/coach list endpoints

## Load Testing And Verification

Run the full verification suite (ACID, race conditions, stress, failure
injection, plus a consistency verifier):

```bash
cd backend/loadtest
python run_all.py
```

Run only the consistency verifier:

```bash
cd backend/loadtest
python verify.py
```

The verifier checks:

- No duplicate `MemberID`, `LogID`, `RecordID`, or `IssueID` across shards.
- Every `TeamMember`, `PerformanceLog`, `MedicalRecord`, and `EquipmentIssue`
  row lives in the shard dictated by `MemberID`.
- Equipment stock invariants aggregate active issues across all shards.
- Auth users resolve to both `member_directory` and a shard `Member` row.
- `olympia_track` no longer exposes runtime copies of sharded tables after
  cutover.

## Compile / Sanity Check

```bash
python -m compileall backend/app backend/benchmark backend/loadtest backend/sql
```
