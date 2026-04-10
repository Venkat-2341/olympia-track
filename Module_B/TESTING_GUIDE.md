# Testing Guide

## Prerequisites

- MySQL is running and reachable with the credentials in `.env` or `.env.example`.
- The app dependencies are installed:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B
pip install -r requirements.txt
```

- The environment includes the shard topology:

```env
TRACK_META_DB=olympia_track
TRACK_LEGACY_DB=olympia_track_legacy
TRACK_SHARD_DBS=olympia_track_shard_0,olympia_track_shard_1,olympia_track_shard_2
SHARD_COUNT=3
SHARD_DEBUG=false
```

## Fresh Bootstrap
Use this when you want a clean post-cutover sharded dataset.

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B
python sql\generate_tamper_triggers.py
mysql -u olympia_app -proot < sql\01_core_tables.sql
mysql -u olympia_app -proot < sql\02_project_tables.sql
mysql -u olympia_app -proot < sql\03_seed_users.sql
mysql -u olympia_app -proot < sql\04_tournament_registration.sql
mysql -u olympia_app -proot < sql\05_indexes.sql
mysql -u olympia_app -proot < sql\06_tamper_detection.sql
```

What this creates:

- `olympia_auth`
- `olympia_track`
- `olympia_track_shard_0`
- `olympia_track_shard_1`
- `olympia_track_shard_2`
- `olympia_track_legacy`

## Migration And Cutover
Use this when starting from an older monolithic `olympia_track` that still contains runtime `Member`, `TeamMember`, `PerformanceLog`, `MedicalRecord`, and `EquipmentIssue` tables.

Preview copy + verification without archiving:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B
python sql\migrate_to_member_shards.py --reset-targets --skip-archive
```

Full migration with archive cutover:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B
python sql\migrate_to_member_shards.py --reset-targets
```

Verification-only run after a copy step:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B
python sql\migrate_to_member_shards.py --verify-only
```

The migration script verifies:

- Source row count equals combined shard count.
- Every member-owned row is in exactly one shard.
- Shard placement matches `MemberID % 3`.
- `member_directory` matches shard `Member` rows.
- Locator tables point to existing shard rows.
- After archive, no sharded runtime table remains visible in `olympia_track`.

## Run The API

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B
uvicorn app.main:app --reload --port 8000
```

Quick health check:

```powershell
curl http://127.0.0.1:8000/health
```

With `SHARD_DEBUG=true`, single-shard routes emit `X-Shard-Target` and fan-out routes emit `X-Shard-Fanout`.

## Demo Queries
Direct-routed query:

```powershell
curl -i --cookie "access_token=<token>; refresh_token=<token>" `
  http://127.0.0.1:8000/api/members/1
```

Expected behavior:

- Data comes from one shard only.
- Response includes `X-Shard-Target: 1` when `SHARD_DEBUG=true`.

Fan-out query:

```powershell
curl -i --cookie "access_token=<token>; refresh_token=<token>" `
  http://127.0.0.1:8000/api/performance-logs
```

Expected behavior:

- Admin requests merge rows from all member shards.
- Response includes `X-Shard-Fanout: 0,1,2` when `SHARD_DEBUG=true`.

## Benchmarking
Run the benchmark pipeline from the `benchmark` directory.

Before/after benchmark with shard-aware SQL workloads:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B\benchmark
python benchmark.py --mode before --n 30
python benchmark.py --slowest --top 5
python benchmark.py --mode after --n 30 --top 5
python benchmark.py --report
```

Or run the shell pipeline on Unix-like environments:

```bash
cd /path/to/DB_Assignment_4/Module_B/benchmark
bash run_benchmark.sh 30
```

Benchmark outputs:

- `benchmark/results/before.json`
- `benchmark/results/after.json`
- `benchmark/results/before_explain.txt`
- `benchmark/results/after_explain.txt`
- `benchmark/results/report.md`

The benchmark now uses:

- `member_directory` for sample member IDs
- direct shard SQL for member-keyed workloads
- fan-out shard workloads for admin/coach list endpoints

## Load Testing And Verification
Run the full verification suite:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B\loadtest
python run_all.py
```

Run only the consistency verifier:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4\Module_B\loadtest
python verify.py
```

Important checks now include:

- No duplicate `MemberID`, `LogID`, `RecordID`, or `IssueID` across shards.
- Every `TeamMember`, `PerformanceLog`, `MedicalRecord`, and `EquipmentIssue` row is stored in the shard dictated by `MemberID`.
- Equipment stock invariants aggregate active issues across all shards.
- Auth users resolve to both `member_directory` and a shard `Member` row.
- `olympia_track` no longer exposes runtime copies of sharded tables after cutover.

## Compile / Sanity Check
Run a compile pass after code changes:

```powershell
cd C:\Users\Tanish\Acad\DB_Assignment_4
python -m compileall Module_B\app Module_B\benchmark Module_B\loadtest Module_B\sql
```

## Submission Checklist

- Fresh bootstrap succeeds.
- Migration verification succeeds on the monolithic source.
- Archive cutover leaves no runtime `Member`-owned table in `olympia_track`.
- Direct-route and fan-out demos show the expected shard debug headers.
- Benchmark report is regenerated.
- Load-test report is regenerated.
- Sharding guide and testing guide are included in the submission bundle.
