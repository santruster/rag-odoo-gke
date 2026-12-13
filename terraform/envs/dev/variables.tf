variable "project_id" {
  description = "GCP project id. No default on purpose: never hardcode it."
  type        = string
}

variable "region" {
  description = "GCP region. The course uses us-central1 (Iowa) everywhere."
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "GCP zone inside the region."
  type        = string
  default     = "us-central1-a"
}

variable "servicio_patron_image" {
  description = "Image the VM runs, e.g. <region>-docker.pkg.dev/PROJECT_ID/infra-cloud-template/app:v1 (class 3 onward). Empty = class 2: the VM serves nginx on port 80."
  type        = string
  default     = ""
}

variable "app_port" {
  type    = number
  default = 8080
}

variable "app_source_ranges" {
  description = "Source ranges allowed on app_port (firewall rule allow-app). Narrow it, e.g. [\"<your-ip>/32\"], for anything like an Anvil RPC."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "enable_artifact_registry" {
  description = "Create the Artifact Registry repository. Off: scripts/bootstrap-gcp.sh creates it, so `terraform destroy` never deletes the images."
  type        = bool
  default     = false
}

variable "enable_vm" {
  description = "Create the VM + data disk of classes 1-2 (not used by rag-odoo-gke)."
  type        = bool
  default     = false
}

variable "enable_gke" {
  description = "Create the GKE cluster (class 5 onward). It costs money while it exists: turn it off after class (enable_gke = false + apply)."
  type        = bool
  default     = false
}

variable "spot" {
  description = "Run the VM as Spot (much cheaper, GCP may stop it). Default: on in dev."
  type        = bool
  default     = true
}

variable "nginx_title" {
  description = "Class 2: title of the nginx page (only used while servicio_patron_image is empty)."
  type        = string
  default     = "Probando nginx para servir un sitio web"
}

# --- rag-odoo-gke ---------------------------------------------------------------
variable "ollama_machine_type" {
  description = "Nodes of the ollama pool (one Ollama replica per node)."
  type        = string
  default     = "e2-standard-4"
}

variable "ollama_max_nodes" {
  description = "Max nodes of the ollama pool = max Ollama replicas (the experiment uses 1, 2 and 3)."
  type        = number
  default     = 3
}

variable "system_machine_type" {
  description = "Nodes of the system pool (API, PostgreSQL, monitoring, Jobs)."
  type        = string
  default     = "e2-standard-2"
}

variable "runtime_service_account" {
  description = "Account id of the Google SA used by rag-api and the Jobs (created by scripts/bootstrap-gcp.sh)."
  type        = string
  default     = "rag-runtime"
}

variable "rag_namespace" {
  type    = string
  default = "rag"
}

variable "rag_ksa" {
  description = "Kubernetes service account of rag-api and the Jobs."
  type        = string
  default     = "rag"
}
