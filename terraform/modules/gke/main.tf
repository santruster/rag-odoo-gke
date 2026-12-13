# GKE, ZONAL (one free-tier control plane, no fixed cost), with Workload
# Identity and one or more node pools.
#
# rag-odoo-gke uses two pools (envs/dev):
#   ollama: e2-standard-4 SPOT, 0..3 nodes, tainted so only Ollama lands there
#           (one replica per node: anti-affinity in the chart);
#   system: e2-standard-2 on-demand, API + PostgreSQL + Prometheus/Grafana + Jobs.
# Without var.node_pools the module keeps the template behaviour: one pool
# built from machine_type / node_count / min_node_count / max_node_count.

data "google_client_config" "current" {}

locals {
  default_pool = {
    pool = {
      machine_type  = var.machine_type
      initial_count = var.node_count
      min_count     = var.min_node_count
      max_count     = var.max_node_count
      spot          = false
      labels        = {}
      taints        = []
    }
  }
  node_pools = length(var.node_pools) > 0 ? var.node_pools : local.default_pool
}

resource "google_container_cluster" "this" {
  name     = var.name
  location = var.zone

  # Pools are managed below so they can be sized/labelled explicitly.
  remove_default_node_pool = true
  initial_node_count       = 1

  network    = var.network_id
  subnetwork = var.subnetwork_id

  deletion_protection = false

  release_channel {
    channel = "REGULAR"
  }

  # Pods authenticate to GCP as a Google service account (no JSON keys).
  workload_identity_config {
    workload_pool = "${data.google_client_config.current.project}.svc.id.goog"
  }

  # Our own kube-prometheus-stack does the monitoring: keep Google's managed
  # Prometheus off (it would duplicate the scraping and cost money).
  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS"]
    managed_prometheus {
      enabled = false
    }
  }
}

resource "google_container_node_pool" "this" {
  for_each = local.node_pools

  name     = each.key
  cluster  = google_container_cluster.this.name
  location = var.zone

  initial_node_count = each.value.initial_count

  autoscaling {
    min_node_count = each.value.min_count
    max_node_count = each.value.max_count
  }

  node_config {
    machine_type = each.value.machine_type
    disk_size_gb = 30
    disk_type    = "pd-standard"
    spot         = each.value.spot

    oauth_scopes = [
      "https://www.googleapis.com/auth/cloud-platform",
    ]

    labels = merge(
      {
        environment = var.environment
        managed_by  = "terraform"
        pool        = each.key
      },
      each.value.labels,
    )

    dynamic "taint" {
      for_each = each.value.taints
      content {
        key    = taint.value.key
        value  = taint.value.value
        effect = taint.value.effect
      }
    }

    # Required on the nodes for Workload Identity.
    workload_metadata_config {
      mode = "GKE_METADATA"
    }
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  lifecycle {
    # The autoscaler changes the size: do not fight it on every plan.
    ignore_changes = [initial_node_count]
  }
}
