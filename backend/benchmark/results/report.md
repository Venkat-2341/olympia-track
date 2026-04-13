# SQL Indexing Benchmark Report

## Response Time Comparison (ms)

| Endpoint | Before mean | After mean | Before p95 | After p95 | Delta p95 (ms) |
|----------|-------------|------------|------------|-----------|----------------|
| `GET /api/performance-logs [coach]` | 15.17 | 14.32 | 20.17 | 17.55 | 2.62 |
| `GET /api/members/1 [coach]` | 12.86 | 13.35 | 17.11 | 16.71 | 0.4 |
| `GET /api/members [admin]` | 12.46 | 13.52 | 15.64 | 16.05 | -0.41 |
| `GET /api/performance-logs [player]` | 12.13 | 9.25 | 14.65 | 10.69 | 3.96 |
| `GET /api/members [coach]` | 11.48 | 12.41 | 14.28 | 15.78 | -1.5 |

## SQL Workload Comparison (ms)

| Workload | Before mean | After mean | Before p95 | After p95 | Delta p95 |
|----------|-------------|------------|------------|-----------|-----------|
| `GET /admin/audit-log` | 19.72 | 19.232 | 20.913 | 21.433 | -0.52 |
| `GET /api/equipment/issues [admin]` | 58.466 | 57.894 | 60.538 | 60.473 | 0.065 |
| `GET /api/equipment/issues [player]` | 19.296 | 19.258 | 20.636 | 20.822 | -0.186 |
| `GET /api/events [admin]` | 19.914 | 19.474 | 21.507 | 21.385 | 0.122 |
| `GET /api/events/1 [admin]` | 18.588 | 19.718 | 19.972 | 21.272 | -1.3 |
| `GET /api/events?sport_id=1` | 18.173 | 19.392 | 19.897 | 20.289 | -0.392 |
| `GET /api/events?tournament_id=1` | 18.778 | 19.627 | 20.393 | 21.414 | -1.021 |
| `GET /api/medical-records/1 [admin]` | 19.48 | 18.945 | 20.257 | 20.157 | 0.1 |
| `GET /api/members [admin]` | 58.668 | 65.958 | 71.42 | 70.716 | 0.704 |
| `GET /api/members/1 [admin]` | 20.216 | 19.898 | 21.75 | 20.903 | 0.847 |
| `GET /api/performance-logs [admin]` | 58.412 | 57.986 | 61.167 | 61.068 | 0.099 |
| `GET /api/performance-logs [coach]` | 58.582 | 57.6 | 61.177 | 59.806 | 1.371 |
| `GET /api/performance-logs [player]` | 19.526 | 19.346 | 21.338 | 21.143 | 0.195 |
| `GET /api/teams [admin]` | 19.299 | 19.573 | 20.31 | 21.142 | -0.832 |
| `GET /api/teams/1 [admin]` | 76.496 | 76.97 | 79.637 | 80.433 | -0.796 |

## EXPLAIN Access Plan Changes

### `GET /admin/audit-log`

**Before:**
```
[db=olympia_auth] audit log
  table=audit_log | type=index | possible_keys=None | key=PRIMARY | rows=100 | Extra=Backward index scan
```
**After:**
```
[db=olympia_auth] audit log
  table=audit_log | type=index | possible_keys=None | key=PRIMARY | rows=100 | Extra=Backward index scan
```

### `GET /api/equipment/issues [admin]`

**Before:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.issue fanout
  table=ei | type=ALL | possible_keys=idx_eqissue_member_date | key=None | rows=6 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.issue fanout
  table=ei | type=ALL | possible_keys=idx_eqissue_member_date | key=None | rows=8 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.issue fanout
  table=ei | type=ALL | possible_keys=idx_eqissue_member_date | key=None | rows=5 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.issue fanout
  table=ei | type=ALL | possible_keys=idx_eqissue_member_date | key=None | rows=6 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.issue fanout
  table=ei | type=ALL | possible_keys=idx_eqissue_member_date | key=None | rows=8 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.issue fanout
  table=ei | type=ALL | possible_keys=idx_eqissue_member_date | key=None | rows=5 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/equipment/issues [player]`

**Before:**
```
[db=olympia_track_shard_1] player issue lookup
  table=m | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=ei | type=ref | possible_keys=idx_eqissue_member_date | key=idx_eqissue_member_date | rows=3 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track_shard_1] player issue lookup
  table=m | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=ei | type=ref | possible_keys=idx_eqissue_member_date | key=idx_eqissue_member_date | rows=3 | Extra=None
  table=e | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/events [admin]`

**Before:**
```
[db=olympia_track] events list
  table=s | type=index | possible_keys=PRIMARY | key=SportName | rows=8 | Extra=Using index; Using temporary; Using filesort
  table=e | type=ref | possible_keys=VenueID,idx_event_sportid_eventdate | key=idx_event_sportid_eventdate | rows=1 | Extra=None
  table=v | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track] events list
  table=s | type=index | possible_keys=PRIMARY | key=SportName | rows=8 | Extra=Using index; Using temporary; Using filesort
  table=e | type=ref | possible_keys=VenueID,idx_event_sportid_eventdate | key=idx_event_sportid_eventdate | rows=1 | Extra=None
  table=v | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/events/1 [admin]`

**Before:**
```
[db=olympia_track] event detail
  table=e | type=const | possible_keys=PRIMARY,VenueID,idx_event_sportid_eventdate | key=PRIMARY | rows=1 | Extra=None
  table=s | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=v | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track] event detail
  table=e | type=const | possible_keys=PRIMARY,VenueID,idx_event_sportid_eventdate | key=PRIMARY | rows=1 | Extra=None
  table=s | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=v | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/events?sport_id=1`

**Before:**
```
[db=olympia_track] events by sport
  table=s | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=ref | possible_keys=VenueID,idx_event_sportid_eventdate | key=idx_event_sportid_eventdate | rows=4 | Extra=None
  table=t | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=v | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track] events by sport
  table=s | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=e | type=ref | possible_keys=VenueID,idx_event_sportid_eventdate | key=idx_event_sportid_eventdate | rows=4 | Extra=None
  table=t | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=v | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/events?tournament_id=1`

**Before:**
```
[db=olympia_track] events by tournament
  table=e | type=ref | possible_keys=VenueID,idx_event_sportid_eventdate,idx_event_tournamentid_eventdate | key=idx_event_tournamentid_eventdate | rows=3 | Extra=None
  table=t | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=v | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track] events by tournament
  table=e | type=ref | possible_keys=VenueID,idx_event_sportid_eventdate,idx_event_tournamentid_eventdate | key=idx_event_tournamentid_eventdate | rows=3 | Extra=None
  table=t | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=v | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/medical-records/1 [admin]`

**Before:**
```
[db=olympia_track_shard_1] player medical
  table=MedicalRecord | type=ref | possible_keys=idx_medical_member_date | key=idx_medical_member_date | rows=2 | Extra=None
```
**After:**
```
[db=olympia_track_shard_1] player medical
  table=MedicalRecord | type=ref | possible_keys=idx_medical_member_date | key=idx_medical_member_date | rows=2 | Extra=None
```

### `GET /api/members [admin]`

**Before:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.Member fanout
  table=Member | type=index | possible_keys=None | key=PRIMARY | rows=6 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.Member fanout
  table=Member | type=index | possible_keys=None | key=PRIMARY | rows=7 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.Member fanout
  table=Member | type=index | possible_keys=None | key=PRIMARY | rows=7 | Extra=None
```
**After:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.Member fanout
  table=Member | type=index | possible_keys=None | key=PRIMARY | rows=6 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.Member fanout
  table=Member | type=index | possible_keys=None | key=PRIMARY | rows=7 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.Member fanout
  table=Member | type=index | possible_keys=None | key=PRIMARY | rows=7 | Extra=None
```

### `GET /api/members/1 [admin]`

**Before:**
```
[db=olympia_track_shard_1] member lookup
  table=Member | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] member teams
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=idx_teammember_memberid_teamid | rows=2 | Extra=None
  table=t | type=eq_ref | possible_keys=PRIMARY,SportID | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] member performance
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=5 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] member medical
  table=MedicalRecord | type=ref | possible_keys=idx_medical_member_date | key=idx_medical_member_date | rows=2 | Extra=None
```
**After:**
```
[db=olympia_track_shard_1] member lookup
  table=Member | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] member teams
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=idx_teammember_memberid_teamid | rows=2 | Extra=None
  table=t | type=eq_ref | possible_keys=PRIMARY,SportID | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] member performance
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=5 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] member medical
  table=MedicalRecord | type=ref | possible_keys=idx_medical_member_date | key=idx_medical_member_date | rows=2 | Extra=None
```

### `GET /api/performance-logs [admin]`

**Before:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.performance fanout
  table=pl | type=ALL | possible_keys=idx_perflog_member_date | key=None | rows=6 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.performance fanout
  table=pl | type=ALL | possible_keys=idx_perflog_member_date | key=None | rows=8 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.performance fanout
  table=pl | type=ALL | possible_keys=idx_perflog_member_date | key=None | rows=6 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.performance fanout
  table=pl | type=ALL | possible_keys=idx_perflog_member_date | key=None | rows=6 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.performance fanout
  table=pl | type=ALL | possible_keys=idx_perflog_member_date | key=None | rows=8 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.performance fanout
  table=pl | type=ALL | possible_keys=idx_perflog_member_date | key=None | rows=6 | Extra=Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/performance-logs [coach]`

**Before:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.coach performance
  table=<subquery2> | type=ALL | possible_keys=None | key=None | rows=None | Extra=Using temporary; Using filesort
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=ALL | possible_keys=PRIMARY | key=None | rows=14 | Extra=Using where
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=Using index
[db=olympia_track_shard_1] olympia_track_shard_1.coach performance
  table=<subquery2> | type=ALL | possible_keys=None | key=None | rows=None | Extra=Using temporary; Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=2 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=tm | type=index | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=idx_teammember_memberid_teamid | rows=7 | Extra=Using index
  table=t | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=Using where
[db=olympia_track_shard_2] olympia_track_shard_2.coach performance
  table=<subquery2> | type=ALL | possible_keys=None | key=None | rows=None | Extra=Using temporary; Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=ALL | possible_keys=PRIMARY | key=None | rows=14 | Extra=Using where
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=Using index
```
**After:**
```
[db=olympia_track_shard_0] olympia_track_shard_0.coach performance
  table=<subquery2> | type=ALL | possible_keys=None | key=None | rows=None | Extra=Using temporary; Using filesort
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=ALL | possible_keys=PRIMARY | key=None | rows=14 | Extra=Using where
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=Using index
[db=olympia_track_shard_1] olympia_track_shard_1.coach performance
  table=<subquery2> | type=ALL | possible_keys=None | key=None | rows=None | Extra=Using temporary; Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=2 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=tm | type=index | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=idx_teammember_memberid_teamid | rows=7 | Extra=Using index
  table=t | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=Using where
[db=olympia_track_shard_2] olympia_track_shard_2.coach performance
  table=<subquery2> | type=ALL | possible_keys=None | key=None | rows=None | Extra=Using temporary; Using filesort
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=1 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=t | type=ALL | possible_keys=PRIMARY | key=None | rows=14 | Extra=Using where
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=Using index
```

### `GET /api/performance-logs [player]`

**Before:**
```
[db=olympia_track_shard_1] player performance
  table=m | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=5 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track_shard_1] player performance
  table=m | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=pl | type=ref | possible_keys=idx_perflog_member_date | key=idx_perflog_member_date | rows=5 | Extra=None
  table=s | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/teams [admin]`

**Before:**
```
[db=olympia_track] global teams
  table=s | type=index | possible_keys=PRIMARY | key=SportName | rows=8 | Extra=Using index; Using temporary; Using filesort
  table=t | type=ref | possible_keys=SportID | key=SportID | rows=1 | Extra=None
  table=md | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track] global teams
  table=s | type=index | possible_keys=PRIMARY | key=SportName | rows=8 | Extra=Using index; Using temporary; Using filesort
  table=t | type=ref | possible_keys=SportID | key=SportID | rows=1 | Extra=None
  table=md | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```

### `GET /api/teams/1 [admin]`

**Before:**
```
[db=olympia_track] team header
  table=t | type=const | possible_keys=PRIMARY,SportID | key=PRIMARY | rows=1 | Extra=None
  table=s | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=md | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_0] olympia_track_shard_0.roster shard
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.roster shard
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.roster shard
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
**After:**
```
[db=olympia_track] team header
  table=t | type=const | possible_keys=PRIMARY,SportID | key=PRIMARY | rows=1 | Extra=None
  table=s | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
  table=md | type=const | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_0] olympia_track_shard_0.roster shard
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_1] olympia_track_shard_1.roster shard
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
[db=olympia_track_shard_2] olympia_track_shard_2.roster shard
  table=tm | type=ref | possible_keys=PRIMARY,idx_teammember_memberid_teamid,idx_teammember_teamid_memberid | key=PRIMARY | rows=1 | Extra=None
  table=m | type=eq_ref | possible_keys=PRIMARY | key=PRIMARY | rows=1 | Extra=None
```
