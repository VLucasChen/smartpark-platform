# Per-pod evidence, in-cluster benchmark

One row per load step and configuration. `spread` is the coefficient of variation of the pods'
request counts in the step (0 = perfectly even). `images` is detector images per pod in the step,
the work each pod does for itself because caches are per pod. `worker CPU` is the busiest load
worker; above 70% of its one-CPU limit the generator may be the limit, not the service.

A pod whose detector counter went backwards between two samples had restarted; it is counted under
`restarted` and left out of that step's image range, because work before the restart is lost.
Samples taken after Locust's last record, when no load was running, are not shown.

## 1 pod(s)

| Users | Requests per pod (min / max) | Spread | Images per pod in step (min / max) | Detection hit rate (min / max) | Service CPU per pod (min / max) | Busiest worker CPU | Restarted |
|---|---|---|---|---|---|---|---|
| 150 | 6442 / 6442 | 0.00 | 162 / 162 | 93% / 93% | 977m / 977m | 17m |  |
| 200 | 9290 / 9290 | 0.00 | 175 / 175 | 94% / 94% | 805m / 805m | 22m |  |
| 250 | 11623 / 11623 | 0.00 | 171 / 171 | 95% / 95% | 747m / 747m | 30m |  |
| 350 | 9415 / 9415 | 0.00 | 226 / 226 | 94% / 94% | 999m / 999m | 27m |  |
| 400 | 12072 / 12072 | 0.00 | 208 / 208 | 94% / 94% | 1000m / 1000m | 37m |  |
| 450 | 10694 / 10694 | 0.00 | 215 / 215 | 93% / 93% | 1000m / 1000m | 33m |  |
| 450 | 12221 / 12221 | 0.00 | 210 / 210 | 92% / 92% | 999m / 999m | 37m |  |

## 2 pod(s)

| Users | Requests per pod (min / max) | Spread | Images per pod in step (min / max) | Detection hit rate (min / max) | Service CPU per pod (min / max) | Busiest worker CPU | Restarted |
|---|---|---|---|---|---|---|---|
| 300 | 5263 / 5589 | 0.03 | 156 / 161 | 91% / 93% | 840m / 1000m | 33m |  |
| 400 | 6668 / 7062 | 0.03 | 170 / 183 | 92% / 93% | 895m / 999m | 54m |  |
| 500 | 6779 / 8134 | 0.09 | 150 / 192 | 92% / 92% | 1000m / 1000m | 34m |  |
| 700 | 5704 / 7605 | 0.14 | 183 / 233 | 91% / 91% | 1000m / 1000m | 33m |  |

## 4 pod(s)

| Users | Requests per pod (min / max) | Spread | Images per pod in step (min / max) | Detection hit rate (min / max) | Service CPU per pod (min / max) | Busiest worker CPU | Restarted |
|---|---|---|---|---|---|---|---|
| 600 | 5435 / 6777 | 0.09 | 140 / 195 | 92% / 93% | 1000m / 1000m | 58m |  |
| 1000 | 4825 / 8639 | 0.25 | 145 / 184 | 85% / 94% | 999m / 1001m | 71m |  |
| 1200 | 4670 / 9515 | 0.28 | 146 / 187 | 86% / 93% | 998m / 1000m | 75m |  |
| 1400 | 4662 / 7612 | 0.18 | 132 / 186 | 79% / 91% | 999m / 1001m | 56m |  |
| 1600 | 0 / 8101 | 0.60 | 136 / 175 | 0% / 89% | 666m / 999m | 66m | 1 |
| 1800 | 0 / 6700 | 1.41 | 121 / 121 | 0% / 77% | 941m / 1000m | 93m | 2 |
| 1800 | 0 / 7314 | 0.71 | 3 / 207 | 0% / 93% | 65m / 1000m | 40m |  |

## 8 pod(s)

| Users | Requests per pod (min / max) | Spread | Images per pod in step (min / max) | Detection hit rate (min / max) | Service CPU per pod (min / max) | Busiest worker CPU | Restarted |
|---|---|---|---|---|---|---|---|
| 1200 | 0 / 5071 | 0.71 | 1 / 162 | 0% / 91% | 989m / 1000m | 65m |  |
| 2000 | 0 / 1653 | 1.00 | 1 / 1 | 0% / 82% | 721m / 999m | 151m | 1 |
| 2400 | 69 / 809 | 0.84 | 3 / 35 | 4% / 96% | 659m / 998m | 140m |  |
| 3200 | 0 / 179 | 1.00 | 0 / 1 | 0% / 5% | 604m / 998m | 156m |  |
| 3600 | 174 / 566 | 0.53 | 18 / 31 | 54% / 57% | 568m / 995m | 140m |  |
| 3600 | 9172 / 9172 | 0.00 | 12 / 12 | 93% / 93% | 610m / 1000m | 124m |  |

