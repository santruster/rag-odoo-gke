# dev environment: wires the modules together. Used from class 2 (VM only)
# through class 5-6 (add GKE) and class 8 (integrator case).
#
# No project id, credentials or other secrets are hardcoded here: they come
# from variables, which in CI are populated from repository variables /
# Workload Identity Federation (see .github/workflows/deploy.yml).

terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  # Class 2 (no image yet): nginx on 80. From class 3: the container on app_port.
  app_port    = var.servicio_patron_image == "" ? 80 : var.app_port
  name_prefix = "infra-cloud-dev"
}

module "network" {
  source = "../../modules/network"

  name_prefix = local.name_prefix
  region      = var.region
  app_port    = local.app_port

  app_source_ranges = var.app_source_ranges
}

# The registry is created by ONE env only (enable_artifact_registry): both
# envs live in the same project and region, so creating it twice fails with
# "409 already exists". The other env just uses its URL.
module "artifact_registry" {
  source = "../../modules/artifact-registry"
  count  = var.enable_artifact_registry ? 1 : 0

  project_id    = var.project_id
  region        = var.region
  repository_id = "infra-cloud-template"
}

module "vm" {
  source = "../../modules/vm"
  count  = var.enable_vm ? 1 : 0

  name            = "${local.name_prefix}-vm"
  zone            = var.zone
  environment     = "dev"
  subnetwork_id   = module.network.subnetwork_id
  container_image = var.servicio_patron_image
  app_port        = local.app_port
  spot            = var.spot
  nginx_title     = var.nginx_title
}

# GKE for rag-odoo-gke: two pools (see modules/gke/main.tf).
module "gke" {
  source = "../../modules/gke"
  count  = var.enable_gke ? 1 : 0

  name          = "${local.name_prefix}-gke"
  zone          = var.zone
  environment   = "dev"
  network_id    = module.network.network_id
  subnetwork_id = module.network.subnetwork_id

  node_pools = {
    ollama = {
      machine_type  = var.ollama_machine_type
      initial_count = 1
      min_count     = 0
      max_count     = var.ollama_max_nodes
      spot          = true
      labels        = {}
      taints        = [{ key = "dedicated", value = "ollama", effect = "NO_SCHEDULE" }]
    }
    system = {
      machine_type  = var.system_machine_type
      initial_count = 1
      min_count     = 1
      max_count     = 2
      spot          = false
      labels        = {}
      taints        = []
    }
  }
}

# Workload Identity: the Kubernetes SA rag/rag (API + Jobs) acts as the Google SA
# rag-runtime (created by scripts/bootstrap-gcp.sh, read/write on the artifacts
# bucket only). The binding needs the cluster: the identity pool
# <project>.svc.id.goog exists only after the first cluster with WI is created.
resource "google_service_account_iam_member" "rag_workload_identity" {
  count = var.enable_gke ? 1 : 0

  service_account_id = "projects/${var.project_id}/serviceAccounts/${var.runtime_service_account}@${var.project_id}.iam.gserviceaccount.com"
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${module.gke[0].workload_pool}[${var.rag_namespace}/${var.rag_ksa}]"
}

locals {
  artifact_registry_url = "${var.region}-docker.pkg.dev/${var.project_id}/infra-cloud-template"
}
