# Layer 4 against layer 7, 2 December 2026

Raw output of `scripts/09_ingress.sh`, written up in [docs/EXPERIMENTS.md](../../docs/EXPERIMENTS.md), section 5.

| Folder | Load sent to | Pods | Load (users) |
|---|---|---|---|
| `l4/` | the `smartpark-api` Service (balanced per connection) | 3 | 100 to 400 by 100 |
| `l7/` | the Ingress's external address (Google's HTTP load balancer, balanced per request) | 3 | 100 to 400 by 100 |

Both runs used the same image, cluster, probe and load shape; each started on fresh pods. The other files at this
level record the Ingress itself: `ingress_status.txt` (its address and backend health once ready),
`ingress_describe.txt`, `ingress_events.txt`, `backend_health.txt` (the load balancer's view of each pod) and
`smoke.txt` (ten consecutive 200s from `/readyz` and one real query through the load balancer).

Each run folder has the same layout as `../liveness/` (see its README), and passes
`RESULTS_DIR=<folder> STEP_SECONDS=120 python scripts/validate_results.py`.
