variable "name" {
  description = "Name prefix for the KMS alias and the IAM role (e.g. ocs-prod)."
  type        = string
}

variable "bucket_name" {
  description = "Globally unique bucket name."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", var.bucket_name)) && !can(regex("\\.\\.", var.bucket_name))
    error_message = "bucket_name must be a valid S3 bucket name (3-63 chars, lowercase, digits, dots, hyphens)."
  }
}

variable "object_prefix" {
  description = "Key prefix written by the OCS (CDRs under <prefix>cdr/, ledger under <prefix>ledger/). The IRSA role can write only below it."
  type        = string
  default     = "ocs/"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-/]*/$", var.object_prefix))
    error_message = "object_prefix must be a non-empty key prefix ending in '/'."
  }
}

variable "glacier_ir_after_days" {
  description = "Days in S3 Standard before transitioning to Glacier Instant Retrieval (disputes and audits concentrate in the first weeks)."
  type        = number
  default     = 90

  validation {
    condition     = var.glacier_ir_after_days >= 1
    error_message = "glacier_ir_after_days must be >= 1."
  }
}

variable "retention_days" {
  description = "Days after which archived objects expire. Set it from the billing-record retention required by the regulator and the contracts."
  type        = number
  default     = 1825
}

variable "noncurrent_version_expiration_days" {
  description = "Days a non-current (overwritten or deleted) version is kept before permanent deletion."
  type        = number
  default     = 30

  validation {
    condition     = var.noncurrent_version_expiration_days >= 1
    error_message = "noncurrent_version_expiration_days must be >= 1."
  }
}

variable "object_lock_enabled" {
  description = "Enable S3 Object Lock (GOVERNANCE mode default retention) so archived billing records cannot be altered or deleted before the lock expires. Decide at creation: enabling it replaces the bucket."
  type        = bool
  default     = false
}

variable "object_lock_days" {
  description = "Default Object Lock retention in days (GOVERNANCE: removable only with s3:BypassGovernanceRetention)."
  type        = number
  default     = 365

  validation {
    condition     = var.object_lock_days >= 1
    error_message = "object_lock_days must be >= 1."
  }
}

variable "kms_deletion_window_days" {
  description = "Waiting period before the CMK is deleted after a destroy."
  type        = number
  default     = 30

  validation {
    condition     = var.kms_deletion_window_days >= 7 && var.kms_deletion_window_days <= 30
    error_message = "kms_deletion_window_days must be between 7 and 30."
  }
}

variable "oidc_provider_arn" {
  description = "EKS IAM OIDC provider ARN trusted by the writer role."
  type        = string
}

variable "namespace" {
  description = "Kubernetes namespace of the OCS release."
  type        = string
  default     = "ocs"
}

variable "service_account" {
  description = "ServiceAccount of the OCS pods (the chart default is the release fullname, \"ocs\")."
  type        = string
  default     = "ocs"
}

variable "allowed_vpc_endpoint_ids" {
  description = "When non-empty, the writer role may only upload through these S3 VPC endpoints (aws:SourceVpce)."
  type        = list(string)
  default     = []
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}
