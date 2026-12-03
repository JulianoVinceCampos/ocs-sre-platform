variable "region" {
  description = "AWS region."
  type        = string
  default     = "sa-east-1"

  validation {
    condition     = can(regex("^[a-z]{2}(-gov)?-[a-z]+-[0-9]$", var.region))
    error_message = "region must be an AWS region code such as sa-east-1."
  }
}

variable "aws_account_id" {
  description = "Account that owns this environment. The provider refuses to run against any other."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account ID."
  }
}

variable "project" {
  description = "Value of the project tag."
  type        = string
  default     = "ocs-sre-platform"
}

variable "owner" {
  description = "Team accountable for the resources (owner tag)."
  type        = string

  validation {
    condition     = length(trimspace(var.owner)) > 0
    error_message = "owner must not be empty."
  }
}

variable "cost_center" {
  description = "Cost center charged for the resources (cost-center tag)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9-]{2,32}$", var.cost_center))
    error_message = "cost_center must be 2-32 alphanumeric/hyphen characters."
  }
}

variable "vpc_cidr" {
  description = "VPC CIDR. Must not overlap prod nor the core-network ranges."
  type        = string
  default     = "10.41.0.0/16"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be a valid IPv4 CIDR."
  }
}

variable "transit_gateway_id" {
  description = "Transit Gateway towards the lab core network (PGW/SMF simulators). Null skips the attachment."
  type        = string
  default     = null

  validation {
    condition     = var.transit_gateway_id == null || can(regex("^tgw-[0-9a-f]{8,17}$", var.transit_gateway_id))
    error_message = "transit_gateway_id must look like tgw-0123456789abcdef0."
  }
}

variable "diameter_client_cidrs" {
  description = "CIDRs allowed on TCP 3868 (lab PGW/SMF simulators, ocs-loadgen hosts)."
  type        = list(string)

  validation {
    condition     = length(var.diameter_client_cidrs) > 0 && alltrue([for c in var.diameter_client_cidrs : can(cidrhost(c, 0)) && c != "0.0.0.0/0"])
    error_message = "diameter_client_cidrs must list at least one valid CIDR and never 0.0.0.0/0."
  }
}

variable "endpoint_public_access_cidrs" {
  description = "Egress CIDRs of the engineers allowed on the public Kubernetes API endpoint."
  type        = list(string)

  validation {
    condition     = length(var.endpoint_public_access_cidrs) > 0 && alltrue([for c in var.endpoint_public_access_cidrs : can(cidrhost(c, 0)) && c != "0.0.0.0/0"])
    error_message = "endpoint_public_access_cidrs must list at least one valid CIDR and never 0.0.0.0/0."
  }
}

variable "cluster_version" {
  description = "EKS Kubernetes version. Upgrade dev first to rehearse the prod upgrade (add-ons, PDBs, OCS drain)."
  type        = string
  default     = "1.34"
}

variable "admin_role_arns" {
  description = "IAM roles with cluster-admin through EKS access entries."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for a in var.admin_role_arns : can(regex("^arn:aws[a-z-]*:iam::[0-9]{12}:role/.+$", a))])
    error_message = "admin_role_arns must contain IAM role ARNs."
  }
}

variable "enable_cluster_creator_admin_permissions" {
  description = "Give cluster-admin to the identity that creates the cluster."
  type        = bool
  default     = true
}

variable "system_node_group" {
  description = "Node group for add-ons and platform workloads."
  type = object({
    instance_types = list(string)
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gib  = optional(number, 30)
  })
  default = {
    instance_types = ["t3.medium"]
    min_size       = 1
    max_size       = 2
    desired_size   = 2
  }
}

variable "charging_node_group" {
  description = "Node group for OCS and DRA. Spot is accepted in dev; diversify instance types to survive reclaims."
  type = object({
    instance_types = list(string)
    capacity_type  = optional(string, "SPOT")
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gib  = optional(number, 30)
    taint          = optional(bool, true)
  })
  default = {
    instance_types = ["c6i.large", "c6a.large", "c5.large", "m6i.large"]
    min_size       = 2
    max_size       = 4
    desired_size   = 3
  }

  validation {
    condition     = var.charging_node_group.capacity_type != "SPOT" || length(var.charging_node_group.instance_types) >= 3
    error_message = "Spot charging nodes need at least 3 instance types to keep capacity through reclaims."
  }
}

variable "ocs_namespace" {
  description = "Namespace of the OCS Helm release (trusted by the IRSA role)."
  type        = string
  default     = "ocs"
}

variable "ocs_service_account" {
  description = "ServiceAccount of the OCS pods (chart default: release fullname)."
  type        = string
  default     = "ocs"
}
