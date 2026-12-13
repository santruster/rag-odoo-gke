variable "name" {
  description = "Cluster name."
  type        = string
}

variable "zone" {
  description = "GCP zone for a zonal (single control plane) cluster. Cheaper than a regional cluster."
  type        = string
}

variable "environment" {
  description = "dev or prod, used for node labels."
  type        = string
}

variable "network_id" {
  type = string
}

variable "subnetwork_id" {
  type = string
}

variable "node_pools" {
  description = "Node pools by name. Empty = one pool named \"pool\" built from the four variables below."
  type = map(object({
    machine_type  = string
    initial_count = number
    min_count     = number
    max_count     = number
    spot          = bool
    labels        = map(string)
    taints = list(object({
      key    = string
      value  = string
      effect = string
    }))
  }))
  default = {}
}

variable "machine_type" {
  description = "Machine type of the default pool (only when node_pools is empty)."
  type        = string
  default     = "e2-small"
}

variable "node_count" {
  description = "Initial node count of the default pool."
  type        = number
  default     = 1
}

variable "min_node_count" {
  type    = number
  default = 1
}

variable "max_node_count" {
  description = "Cap so nobody's HPA experiment burns the budget."
  type        = number
  default     = 3
}
