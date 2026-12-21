# Cluster benchmark

Local docker cluster, 40 iterations per measurement.

## Scatter-gather: serial vs parallel fan-out (3 shards)

| Query | Serial p50 | Parallel p50 | Speed-up |
|---|---|---|---|
| list all members (JOIN-free scan) | 44.77 ms | 57.74 ms | 0.78x |
| per-member best metric (GROUP BY) | 67.59 ms | 46.47 ms | 1.45x |
| active equipment totals (aggregate) | 37.31 ms | 15.87 ms | 2.35x |

## Read replicas under primary load

per-member best metric (GROUP BY) with 6 CPU-bound sessions on each shard primary.

| Routed to | p50 | p95 |
|---|---|---|
| Shard primaries | 79.6 ms | 120.32 ms |
| Shard replicas | 73.16 ms | 153.75 ms |

## API

* Point read (1 shard): p50 53.99 ms, p95 79.19 ms
* Leaderboard (scatter-gather, replicas): p50 24.61 ms
* 16 concurrent clients, 640 point reads: 20.8 req/s, p95 847.45 ms

## Online rebalance

| Job | Bucket moves | Rows moved | Avg write pause | Max write pause |
|---|---|---|---|---|
| efaa6fca | 12 | 3315 | 166.4 ms | 241.0 ms |
| c30187b3 | 12 | 3315 | 143.2 ms | 179.8 ms |
| 06c6f4e4 | 12 | 3315 | 181.8 ms | 303.4 ms |
| 925cab51 | 12 | 3152 | 1775.3 ms | 2838.5 ms |
