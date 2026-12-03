# Terraform

The Google Cloud infrastructure that `scripts/01_setup_gcp.sh` and `scripts/07_incluster.sh` create with `gcloud`,
written as code: the four APIs, the Artifact Registry repository, the assets bucket, the GKE cluster with its
autoscaled node pool, and optionally the tainted load-generator pool.

**Not covered:** the Kubernetes manifests (`k8s/`), building and pushing the image, uploading the model, workload
identity, and the budget. Those stay in the scripts. This is the infrastructure layer, not a full replacement for them.

```bash
cd terraform
cp terraform.tfvars.example terraform.tfvars    # set project_id
terraform init
terraform plan
terraform apply
$(terraform output -raw get_credentials)         # point kubectl at the cluster
terraform destroy                                # when finished: a running cluster is billed by the hour
```

The state is local and ignored by git. Anything you would mind losing deserves a remote backend (a Cloud Storage bucket)
and `deletion_protection = true`.

The assets bucket it creates is private and refuses public access (`public_access_prevention = "enforced"`), and the
cluster has no Workload Identity configured, so the shipped init container, which fetches over plain HTTPS, cannot
read it. The experiments recorded in `docs/EXPERIMENTS.md` used the existing bucket instead, which was readable by
anyone at the time. Using this bucket means enabling Workload Identity with `scripts/06_workload_identity.sh`, passing the names
Terraform used: `PROJECT_ID=... CLUSTER=<name> NODE_POOL=main ASSETS_BUCKET=<project_id>-<assets_bucket_suffix>`.
That script was tested end to end on a cluster made here, against the existing bucket after it had been made
private ([docs/RUNBOOK.md](../docs/RUNBOOK.md#the-assets-bucket-is-private)).

To run beside a cluster already made by the scripts, change `name` and `assets_bucket_suffix`, or the two will collide.
To bring an existing resource under Terraform instead, import it first, for example
`terraform import google_storage_bucket.assets <project>-smartpark-assets`.

CI runs `fmt -check`, `init -backend=false` and `validate`. It cannot plan or apply, because it has no credentials.

## Tested

Applied and destroyed once on 2 December 2026 with Terraform 1.17.2 and the google provider 6.x, beside the existing
deployment (`name = "smartpark-tf"`), from one script that ran `destroy` however `apply` ended:

- `apply` created all 8 resources in about 10 minutes: 8.5 for the cluster, 1.5 for the node pool.
- The cluster was `RUNNING` with the outputs above.
- `destroy` removed all 8 in about 7.5 minutes. Afterwards no cluster, instance, disk, forwarding rule or address was
  left in the project, the four APIs stayed enabled (`disable_on_destroy = false`), and the bucket and repository
  listings showed only what existed before.

The cluster existed for under 20 minutes.

It was then used for real work: four more clusters on the same day, each with three service nodes and the tainted
load-generator pool (`min_nodes = 3`, `max_nodes = 3`, `loadgen_nodes = 2`), for the liveness and capacity
experiments in [docs/EXPERIMENTS.md](../docs/EXPERIMENTS.md). Each was destroyed by `terraform destroy` in the
same script that created it, with a Cloud Scheduler job set to delete the cluster at a fixed time in case the
script could not; that stop was needed once, and worked.
