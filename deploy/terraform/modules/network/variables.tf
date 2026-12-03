variable "name" {
  description = "Name prefix for the VPC and its resources (e.g. ocs-prod)."
  type        = string
}

variable "vpc_cidr" {
  description = "VPC CIDR. Must not overlap the core-network ranges routed through the Transit Gateway."
  type        = string

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0)) && can(regex("/1[6-8]$", var.vpc_cidr))
    error_message = "vpc_cidr must be a valid IPv4 CIDR from /16 to /18: each private subnet takes 1/16 of it and must still hold every node and pod IP of its AZ."
  }
}

variable "az_count" {
  description = "Number of Availability Zones. Three keeps one OCS pod per zone with a zone loss tolerated."
  type        = number
  default     = 3

  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be 2 or 3."
  }
}

variable "single_nat_gateway" {
  description = "One NAT gateway for the whole VPC (cheaper, zonal SPOF for egress) instead of one per AZ."
  type        = bool
  default     = false
}

variable "cluster_name" {
  description = "EKS cluster name, used for the karpenter.sh/discovery subnet tag."
  type        = string
}

variable "flow_log_retention_days" {
  description = "CloudWatch retention of the VPC Flow Logs."
  type        = number
  default     = 90

  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.flow_log_retention_days)
    error_message = "flow_log_retention_days must be a retention value accepted by CloudWatch Logs."
  }
}

variable "flow_log_kms_key_arn" {
  description = "Optional CMK for the Flow Logs log group. Null uses the CloudWatch Logs service key."
  type        = string
  default     = null
}

variable "transit_gateway_id" {
  description = "Transit Gateway carrying the core-network signalling (Direct Connect gateway or peering on the other side). Null skips the attachment."
  type        = string
  default     = null
}

variable "core_network_cidrs" {
  description = "Core-network CIDRs (PGW/PCEF, SMF) routed to the Transit Gateway from the private subnets, where the internal NLB and the DRA pods live."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for c in var.core_network_cidrs : can(cidrhost(c, 0))])
    error_message = "core_network_cidrs must contain valid IPv4 CIDRs."
  }
}

variable "tags" {
  description = "Extra tags for every resource (provider default_tags already carry project/environment/owner/cost-center)."
  type        = map(string)
  default     = {}
}
