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

To run beside a cluster already made by the scripts, change `name` and `assets_bucket_suffix`, or the two will collide.
To bring an existing resource under Terraform instead, import it first, for example
`terraform import google_storage_bucket.assets <project>-smartpark-assets`.

CI runs `fmt -check`, `init -backend=false` and `validate`. It cannot plan or apply, because it has no credentials.
