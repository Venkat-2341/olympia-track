# Load Test & Failure Simulation Report

**Generated:** 2026-04-13 19:25:49
**Total Duration:** 873.3s

## 1. Race Condition Tests

| Test | Passed | Details |
|------|--------|---------|
| RC-1: Equipment Issue Race | PASS | success_count=5, fail_count=15, db_issued=5 |
| RC-2: Tournament Registration Race | PASS | success_count=1, fail_count=9, db_count=1 |
| RC-3: Concurrent ID Generation | PASS | success_count=3, fail_count=17, duplicates=0 |

## 2. ACID Verification

| Property | Test | Passed | Details |
|----------|------|--------|---------|
| Atomicity | Atomicity: Cross-DB Member Creation | PASS | orphan=no |
| Consistency | Consistency: Invariant Checks | PASS | {'equipment_qty': True, 'no_dup_registrations': True, 'no_negatives': True} |
| Isolation | Isolation: No Dirty Reads | PASS | reads_before_commit=[10] |
| Isolation | Isolation: Valid States Only | PASS | success_count=3, final_available=7 |
| Durability | Durability: Committed Data Persistence | PASS |  |

## 3. Failure Simulation

| Test | Passed | Details |
|------|--------|---------|
| FS-1: Connection Kill | PASS | connections_killed=3, orphans=0 |
| FS-2: Pool Exhaustion | PASS | pool_errors=13, recovered=True |
| FS-3: Full Stack Restart Verification | PASS | issue_count=0 |

## 4. Stress Test — Load Profiles

| Profile | Passed | Correctness | Requests | Failure Rate | Mean (ms) | p95 (ms) | RPS |
|---------|--------|-------------|----------|--------------|-----------|----------|-----|
| Medium | PASS | PASS | 5987 | 2.25% | 23.49 | 41.0 | 19.96 |
| Heavy | PASS | PASS | 14506 | 7.72% | 41.62 | 110.0 | 48.35 |
| Spike | FAIL | PASS | 3300 | 15.55% | 159.91 | 1200.0 | 27.5 |

### Ramp to Breaking Point (ST-2)

**Breaking point:** 50
**Max sustained users:** 50

| Users | Status | Failure Rate | p95 (ms) | RPS |
|-------|--------|--------------|----------|-----|
| 50 | breaking_point | 28.4% | 200.0 | 5.63 |

## 5. Database Consistency Report

| Check | Result |
|-------|--------|
| equipment_invariant | PASS |
| no_duplicate_registrations | PASS |
| no_duplicate_member_ids | PASS |
| no_duplicate_child_ids | PASS |
| cross_db_consistency | PASS |
| no_negative_quantities | PASS |
| no_orphan_members | PASS |
| correct_shard_placement | PASS |
| locator_integrity | PASS |
| directory_integrity | PASS |
| meta_runtime_tables_removed | PASS |

## 6. Requirement Mapping

| Requirement | Evidence | Result |
|-------------|----------|--------|
| Concurrent usage safety | RC-1: Equipment Issue Race | PASS |
| Race condition testing | RC-2: Tournament Registration Race | PASS |
| Atomicity / rollback | Atomicity: Cross-DB Member Creation | PASS |
| Isolation | Isolation: No Dirty Reads | PASS |
| Durability after restart | FS-3: Full Stack Restart Verification | PASS |
| Stress testing under load | ST-1: Load Profiles (Medium/Heavy/Spike) | FAIL |
| Correctness under stress (ACID invariants) | Post-stress invariant checks per profile | PASS |
| Breaking point analysis | ST-2: Ramp to Breaking Point | PASS |

## Summary

- **Test Scenarios:** 14/15 passed
- **DB Checks:** 11/11 passed
- **Duration:** 873.3s