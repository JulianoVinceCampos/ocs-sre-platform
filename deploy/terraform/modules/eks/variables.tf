variable "cluster_name" {
  description = "EKS cluster name."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,28}$", var.cluster_name))
    error_message = "cluster_name must be lowercase alphanumeric/hyphen, 2-29 characters: it becomes the \"<name>-cluster-\" IAM role name prefix, limited to 38 characters."
  }
}

variable "cluster_version" {
  description = "Kubernetes minor version. Track EKS standard support: a version in extended support is billed at a higher hourly rate."
  type        = string

  validation {
    condition     = can(regex("^1\\.(2[7-9]|3[0-9])$", var.cluster_version))
    error_message = "cluster_version must be 1.27 or newer (the ocs chart requires kubeVersion >= 1.27), e.g. \"1.34\"."
  }
}

variable "vpc_id" {
  description = "VPC ID from the network module."
  type        = string
}

variable "vpc_cidr_block" {
  description = "VPC CIDR; NLB health checks to the DRA admin port originate from it."
  type        = string
}

variable "private_subnet_ids" {
  description = "Private subnets for the worker nodes (and pods, VPC CNI)."
  type        = list(string)

  validation {
    condition     = length(var.private_subnet_ids) >= 2
    error_message = "At least two private subnets in distinct AZs are required."
  }
}

variable "intra_subnet_ids" {
  description = "Intra subnets (no internet route) for the control-plane ENIs."
  type        = list(string)
}

variable "endpoint_public_access" {
  description = "Expose the Kubernetes API endpoint publicly (restricted to endpoint_public_access_cidrs). Private access is always on."
  type        = bool
  default     = false
}

variable "endpoint_public_access_cidrs" {
  description = "CIDRs allowed on the public API endpoint when it is enabled."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for c in var.endpoint_public_access_cidrs : can(cidrhost(c, 0)) && c != "0.0.0.0/0"])
    error_message = "endpoint_public_access_cidrs must be valid CIDRs and must not contain 0.0.0.0/0."
  }
}

variable "diameter_client_cidrs" {
  description = "Core-network CIDRs (PGW/PCEF, SMF) allowed to reach the DRA pods on TCP 3868 through the internal NLB."
  type        = list(string)

  validation {
    condition     = length(var.diameter_client_cidrs) > 0 && alltrue([for c in var.diameter_client_cidrs : can(cidrhost(c, 0)) && c != "0.0.0.0/0"])
    error_message = "diameter_client_cidrs must list at least one valid CIDR and never 0.0.0.0/0."
  }
}

variable "admin_role_arns" {
  description = "IAM roles granted AmazonEKSClusterAdminPolicy through EKS access entries (e.g. the SRE break-glass role)."
  type        = list(string)
  default     = []
}

variable "enable_cluster_creator_admin_permissions" {
  description = "Grant cluster-admin to the identity running Terraform. Prefer admin_role_arns in shared environments."
  type        = bool
  default     = true
}

variable "control_plane_log_retention_days" {
  description = "CloudWatch retention of the control-plane logs (api, audit, authenticator)."
  type        = number
  default     = 90
}

variable "system_node_group" {
  description = "Managed node group for cluster add-ons and platform workloads."
  type = object({
    instance_types = list(string)
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gib  = optional(number, 50)
  })

  validation {
    condition     = var.system_node_group.min_size <= var.system_node_group.desired_size && var.system_node_group.desired_size <= var.system_node_group.max_size
    error_message = "system_node_group must satisfy min_size <= desired_size <= max_size."
  }
}

variable "charging_node_group" {
  description = "Managed node group dedicated to the charging path (OCS and DRA): label workload=charging, optional NoSchedule taint."
  type = object({
    instance_types = list(string)
    capacity_type  = optional(string, "ON_DEMAND")
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gib  = optional(number, 50)
    taint          = optional(bool, true)
  })

  validation {
    condition     = contains(["ON_DEMAND", "SPOT"], var.charging_node_group.capacity_type)
    error_message = "charging_node_group.capacity_type must be ON_DEMAND or SPOT."
  }

  validation {
    condition     = var.charging_node_group.min_size <= var.charging_node_group.desired_size && var.charging_node_group.desired_size <= var.charging_node_group.max_size
    error_message = "charging_node_group must satisfy min_size <= desired_size <= max_size."
  }
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}
