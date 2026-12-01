variable "project_id" {
  description = "Google Cloud project to create the resources in. No default on purpose: nothing should fall back to whatever gcloud happens to point at."
  type        = string
}

variable "region" {
  type    = string
  default = "australia-southeast1"
}

variable "zone" {
  description = "A zonal cluster, because GKE's free tier covers one zonal cluster's management fee."
  type        = string
  default     = "australia-southeast1-a"
}

variable "name" {
  description = "Name of the cluster and the Artifact Registry repository. Change it to run beside a cluster made with the gcloud scripts."
  type        = string
  default     = "smartpark"
}

variable "assets_bucket_suffix" {
  description = "The assets bucket is called <project_id>-<suffix>."
  type        = string
  default     = "smartpark-assets"
}

variable "machine_type" {
  description = "4 vCPU / 16 GiB gives three 1 vCPU pods per node, see scripts/env.sh for the pricing comparison."
  type        = string
  default     = "e2-standard-4"
}

variable "disk_type" {
  type    = string
  default = "pd-standard"
}

variable "min_nodes" {
  type    = number
  default = 1
}

variable "max_nodes" {
  type    = number
  default = 3
}

variable "loadgen_nodes" {
  description = "Nodes in the tainted load-generator pool used by scripts/07_incluster.sh. 0 creates no pool."
  type        = number
  default     = 0
}

variable "deletion_protection" {
  description = "Set true for anything you would mind losing. The default is false because this is a demo cluster that is created and destroyed on purpose."
  type        = bool
  default     = false
}
