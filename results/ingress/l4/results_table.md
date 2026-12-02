| Pods | Highest step meeting SLO (fail≤1%, avg≤4 s) | Avg latency there (ms) | Worst sampled p95 there (ms) | Goodput there (req/s) | Failure rate there | Peak goodput (req/s @ users) | 503 shed (run) | Other HTTP errors (run) | No response (run) | Goodput per pod vs 1 pod |
|---|---|---|---|---|---|---|---|---|---|---|
| 3 | 400 | 1681 | 21000 | 110.77 | 0.0% | 117.39 @ 300 | 23 | 0 | 0 | n/a (no 1-pod run here) |

Every number left of "Peak goodput" comes from the same load step. The three
failure counts are totals for the whole run. "Worst sampled p95" is the largest
per-row 95th percentile inside that step, not the percentile of its raw samples.

First step of each run left out, because it starts on cold caches:
- pods_3_stats_history.csv: 100 users
