# Private assets bucket through Workload Identity, 3 December 2026

Raw output of a test of `scripts/06_workload_identity.sh` on a one-node cluster made by `terraform/` (GKE 1.36),
against the private assets bucket. Written up in [docs/RUNBOOK.md](../../docs/RUNBOOK.md#the-assets-bucket-is-private)
and [docs/POSTMORTEMS.md](../../docs/POSTMORTEMS.md), entry 11. Project IDs and email addresses are replaced with
placeholders such as `<project>`.

The files at this level are from the fourth run, which passed:

| File | What it shows |
|---|---|
| `anonymous_before.txt` | The bucket answered 403 to anonymous requests before the test |
| `step1_before_06.txt` | The shipped `curl` init container stopped at `Init:Error`, exit 22, `403` |
| `step2_06_output.txt` | The script's output: Workload Identity enabled, node pool updated, service account created and bound, init container swapped, rollout finished; exit 0 |
| `step3_after_06.txt` | The pods afterwards: init image `google/cloud-sdk:slim`, exit 0, log `model: 42M, images: 300`, QoS `Guaranteed`, service account `smartpark`. Two pods are listed because the check ran while the rollout was replacing one with the other; both used the new init container |
| `step4_serving.txt` | `/readyz` answered `ready` with detector `yolo`; a `find-carparks` query returned 3 car parks; the stats showed 300 images and 20 car parks |
| `anonymous_after.txt` | The bucket still answered 403 to anonymous requests |

Each earlier run found one bug, fixed before the next:

| Folder | Where it stopped | Fix |
|---|---|---|
| `attempt1_wrong_project/` | The script's first step: `gcloud` used another project on the same account | `env.sh` exports `CLOUDSDK_CORE_PROJECT=$PROJECT_ID` |
| `attempt2_last_line/` | The script's last line, under `set -u`, after its work had succeeded: the new pod was Ready | The variable has a default |
| `attempt3_iam_not_ready/` | Granting the bucket role to the service account created moments before: `does not exist` | Both IAM bindings retry for up to two minutes |

After each run the cluster, the test service accounts and the bucket binding were deleted, and the project was
checked for anything left: no cluster, instance, disk, forwarding rule, address or scheduler job, and no public or
test principal on the bucket. The third run lost its network connection during cleanup; the Cloud Scheduler job
deleted the cluster at its set time, and the rest was removed and checked by hand.
