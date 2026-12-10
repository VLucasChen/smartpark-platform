| Pods | Highest step meeting SLO (fail≤1%, avg≤4 s) | Avg latency there (ms) | Worst sampled p95 there (ms) | Goodput there (req/s) | Failure rate there | Peak goodput (req/s @ users) | 503 shed (run) | Other HTTP errors (run) | No response (run) | Goodput per pod vs 1 pod |
|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 600 | 1288 | 15000 | 182.29 | 0.3% | 195.65 @ 500 | 2367 | 0 | 0 | n/a (no 1-pod run here) |

Every number left of "Peak goodput" comes from the same load step. The three
failure counts are totals for the whole run. "Worst sampled p95" is the largest
per-row 95th percentile inside that step, not the percentile of its raw samples.

Windows dropped as not part of one contiguous run:
- pods_4_stats_history.csv: 100 users dropped (requests=0, span=0s)

First step of each run left out, because it starts on cold caches:
- pods_4_stats_history.csv: 200 users
