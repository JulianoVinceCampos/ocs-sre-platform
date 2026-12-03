data "aws_caller_identity" "current" {}

locals {
  environment  = "prod"
  name         = "ocs-${local.environment}"
  cluster_name = local.name
}

# Account-level and region-wide: every new EBS volume (node root disks, OCS PVCs) is
# encrypted even if a StorageClass forgets to ask for it.
resource "aws_ebs_encryption_by_default" "this" {
  enabled = true
}

module "network" {
  source = "../../modules/network"

  name         = local.name
  vpc_cidr     = var.vpc_cidr
  az_count     = 3
  cluster_name = local.cluster_name

  # One NAT gateway per AZ: an AZ outage does not take egress of the other two with it.
  single_nat_gateway = false

  flow_log_retention_days = var.flow_log_retention_days

  # Diameter path: core network -> Direct Connect -> TGW -> internal NLB -> DRA.
  transit_gateway_id = var.transit_gateway_id
  core_network_cidrs = var.diameter_client_cidrs
}

module "eks" {
  source = "../../modules/eks"

  cluster_name    = local.cluster_name
  cluster_version = var.cluster_version

  vpc_id             = module.network.vpc_id
  vpc_cidr_block     = module.network.vpc_cidr_block
  private_subnet_ids = module.network.private_subnet_ids
  intra_subnet_ids   = module.network.intra_subnet_ids

  # Private API endpoint only: operators reach it through the corporate network.
  endpoint_public_access = false

  diameter_client_cidrs                    = var.diameter_client_cidrs
  admin_role_arns                          = var.admin_role_arns
  enable_cluster_creator_admin_permissions = var.enable_cluster_creator_admin_permissions
  control_plane_log_retention_days         = 365

  system_node_group   = var.system_node_group
  charging_node_group = var.charging_node_group
}

module "cdr_archive" {
  source = "../../modules/cdr-archive"

  name        = local.name
  bucket_name = "${local.name}-cdr-archive-${data.aws_caller_identity.current.account_id}"

  glacier_ir_after_days = var.cdr_glacier_ir_after_days
  retention_days        = var.cdr_retention_days

  # Billing-record integrity: archived CDRs and ledger files cannot be rewritten or deleted
  # while locked, except by a principal holding s3:BypassGovernanceRetention.
  object_lock_enabled = true
  object_lock_days    = var.cdr_object_lock_days

  oidc_provider_arn = module.eks.oidc_provider_arn
  namespace         = var.ocs_namespace
  service_account   = var.ocs_service_account

  # Uploads only from inside the VPC, through the S3 gateway endpoint.
  allowed_vpc_endpoint_ids = [module.network.s3_vpc_endpoint_id]
}
