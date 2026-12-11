| Pods | Highest step meeting SLO (fail≤1%, avg≤4 s) | Avg latency there (ms) | Worst sampled p95 there (ms) | Goodput there (req/s) | Failure rate there | Peak goodput (req/s @ users) | 503 shed (run) | Other HTTP errors (run) | No response (run) | Goodput per pod vs 1 pod |
|---|---|---|---|---|---|---|---|---|---|---|
| 8 | 3800 | 3190 | 18000 | 730.55 | 0.8% | 806.13 @ 3600 | 0 | 5330 | 0 | n/a (no 1-pod run here) |

Every number left of "Peak goodput" comes from the same load step. The three
failure counts are totals for the whole run. "Worst sampled p95" is the largest
per-row 95th percentile inside that step, not the percentile of its raw samples.

Windows dropped as not part of one contiguous run:
- pods_8_stats_history.csv: 100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 200 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 500 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 900 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1500 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1900 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2500 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2900 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3500 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3900 users dropped (requests=0, span=0s)

First step of each run left out, because it starts on cold caches:
- pods_8_stats_history.csv: 400 users
