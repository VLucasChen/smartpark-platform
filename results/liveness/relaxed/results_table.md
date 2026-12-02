| Pods | Highest step meeting SLO (fail≤1%, avg≤4 s) | Avg latency there (ms) | Worst sampled p95 there (ms) | Goodput there (req/s) | Failure rate there | Peak goodput (req/s @ users) | 503 shed (run) | Other HTTP errors (run) | No response (run) | Goodput per pod vs 1 pod |
|---|---|---|---|---|---|---|---|---|---|---|
| 4 | none | 1011 | 13000 | 194.40 | 1.9% | 241.46 @ 1600 | 23591 | 381 | 5 | n/a (no 1-pod run here) |

Every number left of "Peak goodput" comes from the same load step. The three
failure counts are totals for the whole run. "Worst sampled p95" is the largest
per-row 95th percentile inside that step, not the percentile of its raw samples.

Windows dropped as not part of one contiguous run:
- pods_4_stats_history.csv: 100 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 200 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 300 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 500 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 700 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 900 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 1100 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 1300 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 1500 users dropped (requests=0, span=0s)

First step of each run left out, because it starts on cold caches:
- pods_4_stats_history.csv: 400 users
