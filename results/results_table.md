| Pods | Highest step meeting SLO (fail≤1%, avg≤4 s) | Avg latency there (ms) | Worst sampled p95 there (ms) | Goodput there (req/s) | Failure rate there | Peak goodput (req/s @ users) | 503 shed (run) | Other HTTP errors (run) | No response (run) | Goodput per pod vs 1 pod |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 330 | 456 | 2900 | 141.04 | 0.0% | 141.04 @ 330 | 55 | 0 | 0 | 100% |
| 2 | 360 | 199 | 600 | 164.28 | 0.0% | 164.28 @ 360 | 0 | 0 | 0 | 58% |
| 4 | 360 | 505 | 780 | 140.13 | 0.3% | 153.42 @ 330 | 0 | 0 | 35 | 25% |
| 8 | 360 | 1398 | 1700 | 105.98 | 0.2% | 133.42 @ 330 | 0 | 0 | 37 | 9% |

Every number left of "Peak goodput" comes from the same load step. The three
failure counts are totals for the whole run. "Worst sampled p95" is the largest
per-row 95th percentile inside that step, not the percentile of its raw samples.
