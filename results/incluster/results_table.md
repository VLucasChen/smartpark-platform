| Pods | Highest step meeting SLO (fail≤1%, avg≤4 s) | Avg latency there (ms) | Worst sampled p95 there (ms) | Goodput there (req/s) | Failure rate there | Peak goodput (req/s @ users) | 503 shed (run) | Other HTTP errors (run) | No response (run) | Goodput per pod vs 1 pod |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 200 | 326 | 6400 | 85.67 | 0.3% | 108.49 @ 450 | 4315 | 0 | 0 | 100% |
| 2 | none | 1099 | 14000 | 131.95 | 3.2% | 138.74 @ 900 | 9335 | 26 | 0 | 77% |
| 4 | none | 1507 | 23000 | 215.08 | 8.2% | 215.08 @ 800 | 23954 | 1455 | 4 | 63% |
| 8 | none | 3205 | 53000 | 265.90 | 11.1% | 392.55 @ 2400 | 34023 | 3071 | 1070 | 39% |

Every number left of "Peak goodput" comes from the same load step. The three
failure counts are totals for the whole run. "Worst sampled p95" is the largest
per-row 95th percentile inside that step, not the percentile of its raw samples.

Windows dropped as not part of one contiguous run:
- pods_1_stats_history.csv: 100 users dropped (requests=0, span=0s)
- pods_2_stats_history.csv: 100 users dropped (requests=0, span=0s)
- pods_2_stats_history.csv: 200 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 100 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 200 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 300 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 400 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 500 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 700 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 900 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 1100 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 1300 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 1500 users dropped (requests=0, span=0s)
- pods_4_stats_history.csv: 1700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 200 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 400 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 500 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 600 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 800 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 900 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1000 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1400 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1500 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1800 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 1900 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2200 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2500 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2600 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2700 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 2900 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3000 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3100 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3300 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3400 users dropped (requests=0, span=0s)
- pods_8_stats_history.csv: 3500 users dropped (requests=0, span=0s)

First step of each run left out, because it starts on cold caches:
- pods_1_stats_history.csv: 150 users
- pods_2_stats_history.csv: 300 users
- pods_4_stats_history.csv: 600 users
- pods_8_stats_history.csv: 1200 users
