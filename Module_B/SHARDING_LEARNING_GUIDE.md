# Broad Member-Centric Sharding Guide

## Overview
This module uses broad member-centric sharding for member-owned operational data.

- Shard key: `MemberID`
- Routing rule: `shard_id = MemberID % 3`
- Shard databases:
  - `olympia_track_shard_0`
  - `olympia_track_shard_1`
  - `olympia_track_shard_2`
- Metadata/global database: `olympia_track`
- Legacy archive database: `olympia_track_legacy`

The API surface stays the same. Sharding is handled inside the database/service layer.

## Why `MemberID`
`MemberID` was chosen because it is:

- High-cardinality across players, coaches, and admins.
- Stable over the lifetime of a member.
- Already present on the main read/write paths for portfolio, medical, performance, and equipment flows.
- A natural ownership key for member-owned operational records.

This gives us direct routing for many requests while keeping coordination tables global.

## Why Hash-Based Partitioning
Hash partitioning with `MemberID % 3` was chosen because it is simple, deterministic, and evenly spreads inserts under normal growth.

- Direct lookups are cheap because the owning shard is computable immediately.
- New members distribute predictably without maintaining range boundaries.
- The app avoids hotspotting on a single sport/team/tournament dimension.

Expected distribution for sequential IDs is near-even. The main skew risk is behavioral, not mathematical: if a few members generate disproportionately more logs or equipment activity, their shards can still see heavier write load.

## Table Placement
Sharded tables:

- `Member`
- `TeamMember`
- `PerformanceLog`
- `MedicalRecord`
- `EquipmentIssue`

Global tables in `olympia_track`:

- `Sport`
- `Venue`
- `Tournament`
- `Event`
- `Team`
- `Participation`
- `TournamentRegistration`
- `Equipment`
- `PracticeSession`

Metadata tables in `olympia_track`:

- `member_directory`
- `performance_log_locator`
- `medical_record_locator`
- `equipment_issue_locator`
- `id_counters`

## Routing Model
Single-member reads and writes:

- Compute `shard_id = MemberID % 3`.
- Query only that shard for `Member`, `TeamMember`, `PerformanceLog`, `MedicalRecord`, and `EquipmentIssue`.

Lookup-by-record-ID reads:

- `PerformanceLog`, `MedicalRecord`, and `EquipmentIssue` use locator tables in `olympia_track`.
- The locator gives both `member_id` and `shard_id`, so the app can jump directly to the owning shard.

Fan-out reads:

- Admin-wide lists fan out to all three shards.
- Coach-scoped lists first determine the managed member IDs, then only query the required shards.
- Results are merged and sorted in the service layer.

Cross-shard global checks:

- Equipment availability is computed from global `Equipment` plus active issue totals aggregated from every shard.
- Team roster reads collect `TeamMember` rows from all shards, then enrich from shard `Member` rows or `member_directory`.

## ID Generation
Globally unique IDs for sharded entities are allocated from `olympia_track.id_counters`.

Entities using global counters:

- `MemberID`
- `LogID`
- `RecordID`
- `IssueID`

This avoids per-shard `MAX(id)+1` races and keeps locator tables unique across the full topology.

## Legacy Archive Cutover
The old monolithic copies of sharded runtime tables are not kept in `olympia_track` after cutover.

Cutover flow:

1. Copy source rows from the monolithic runtime tables into shard DBs.
2. Populate `member_directory` and locator tables.
3. Verify counts, placement, duplicates, and locator/directory integrity.
4. Move monolithic runtime tables into `olympia_track_legacy` with `_legacy` suffixes.
5. Leave `olympia_track` as the metadata/global runtime database only.

Archived tables should only be used for migration audit tooling, not application runtime reads.

## Scalability Trade-Offs
Benefits:

- Member-scoped APIs scale horizontally without changing public routes.
- Heavy list endpoints can parallelize or fan out by shard.
- Global tables remain simple for tournament/event/equipment coordination logic.

Trade-offs:

- Fan-out queries cost more than single-shard lookups.
- Cross-shard invariants require application-level checks instead of database foreign keys.
- Some global writes, especially equipment issue flows, still coordinate through `olympia_track`.

## CAP-Style Notes
This design prefers consistency inside a single MySQL deployment over shard autonomy.

- Counters, metadata, and global coordination stay centralized in `olympia_track`.
- Shards improve operational scale for member-owned data, but the design is not independently available under metadata-db failure.
- The approach is appropriate for an educational broad-sharding assignment because it demonstrates routing, verification, and archive cutover without introducing distributed transactions across separate servers.

## Limitations And Future Work
- Shards are simulated as separate databases on one MySQL server, not physically separate hosts.
- Fan-out queries are executed serially in the current Python implementation.
- `write_audit_log()` still uses a separate auth connection, so audit writes are not transactionally coupled to business writes.
- Future improvements could add parallel fan-out, background rebalancing, shard-aware observability dashboards, and a dedicated migration rollback flow.
