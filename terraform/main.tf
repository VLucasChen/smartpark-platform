# The infrastructure that scripts/01_setup_gcp.sh and scripts/07_incluster.sh create with gcloud,
# written as code so it can be planned, reviewed and destroyed in one step.
# Not covered: the Kubernetes manifests (k8s/), the image build (scripts/03) and the budget.

locals {
  apis = [
    "container.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "storage.googleapis.com",
  ]
}

resource "google_project_service" "api" {
  for_each = toset(local.apis)

  service = each.value
  # Leave the API enabled on destroy: other things in the project (Cloud Run, Cloud Build) use it.
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "images" {
  repository_id = var.name
  location      = var.region
  format        = "DOCKER"
  description   = "SmartPark images"

  depends_on = [google_project_service.api]
}

resource "google_storage_bucket" "assets" {
  name                        = "${var.project_id}-${var.assets_bucket_suffix}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  # Model weights and images can be uploaded again, so a destroy may remove them.
  force_destroy = true

  depends_on = [google_project_service.api]
}

resource "google_container_cluster" "main" {
  name     = var.name
  location = var.zone

  # The default pool cannot be configured in place, so create the cluster with a throwaway one
  # and manage the real pool as its own resource below.
  remove_default_node_pool = true
  initial_node_count       = 1

  release_channel {
    channel = "REGULAR"
  }
  ip_allocation_policy {}
  deletion_protection = var.deletion_protection

  depends_on = [google_project_service.api]
}

resource "google_container_node_pool" "main" {
  name     = "main"
  cluster  = google_container_cluster.main.id
  location = var.zone

  initial_node_count = var.min_nodes
  autoscaling {
    min_node_count = var.min_nodes
    max_node_count = var.max_nodes
  }

  node_config {
    machine_type = var.machine_type
    disk_type    = var.disk_type
    disk_size_gb = 50
    # gke-default includes read-only access to Cloud Storage, which the init container needs.
    oauth_scopes = [
      "https://www.googleapis.com/auth/devstorage.read_only",
      "https://www.googleapis.com/auth/logging.write",
      "https://www.googleapis.com/auth/monitoring",
      "https://www.googleapis.com/auth/service.management.readonly",
      "https://www.googleapis.com/auth/servicecontrol",
      "https://www.googleapis.com/auth/trace.append",
    ]
  }
}

# Only for the in-cluster load tests: the tainted nodes keep the load generator off the nodes that
# are being measured.
resource "google_container_node_pool" "loadgen" {
  count = var.loadgen_nodes > 0 ? 1 : 0

  name       = "loadgen"
  cluster    = google_container_cluster.main.id
  location   = var.zone
  node_count = var.loadgen_nodes

  node_config {
    machine_type = var.machine_type
    disk_type    = var.disk_type
    disk_size_gb = 50
    taint {
      key    = "dedicated"
      value  = "loadgen"
      effect = "NO_SCHEDULE"
    }
  }
}
