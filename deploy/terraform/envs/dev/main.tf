data "aws_caller_identity" "current" {}

locals {
  environment  = "dev"
  name         = "ocs-${local.environment}"
  cluster_name = local.name
}

resource "aws_ebs_encryption_by_default" "this" {
  enabled = true
}

module "network" {
  source = "../../modules/network"

  name         = local.name
  vpc_cidr     = var.vpc_cidr
  az_count     = 3
  cluster_name = local.cluster_name

  # Single NAT gateway: roughly a third of the NAT hourly cost; an AZ outage only takes
  # egress (image pulls) of dev down, not the Diameter path.
  single_nat_gateway = true

  flow_log_retention_days = 14

  transit_gateway_id = var.transit_gateway_id
  core_network_cidrs = var.diameter_client_cidrs
}

# Accepted risk in dev only (deploy/terraform/README.md, "Riscos aceitos"): public API
# endpoint, limited to endpoint_public_access_cidrs (validation refuses 0.0.0.0/0). Prod
# keeps it off and is still gated by the scanner.
#trivy:ignore:AWS-0040:exp:2027-06-30
module "eks" {
  source = "../../modules/eks"

  cluster_name    = local.cluster_name
  cluster_version = var.cluster_version

  vpc_id             = module.network.vpc_id
  vpc_cidr_block     = module.network.vpc_cidr_block
  private_subnet_ids = module.network.private_subnet_ids
  intra_subnet_ids   = module.network.intra_subnet_ids

  # Public endpoint allowed in dev, restricted to the engineers' egress CIDRs.
  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.endpoint_public_access_cidrs

  diameter_client_cidrs                    = var.diameter_client_cidrs
  admin_role_arns                          = var.admin_role_arns
  enable_cluster_creator_admin_permissions = var.enable_cluster_creator_admin_permissions
  control_plane_log_retention_days         = 14

  system_node_group   = var.system_node_group
  charging_node_group = var.charging_node_group
}

module "cdr_archive" {
  source = "../../modules/cdr-archive"

  name        = local.name
  bucket_name = "${local.name}-cdr-archive-${data.aws_caller_identity.current.account_id}"

  # Short retention, no Object Lock: dev archives are test data and must be disposable.
  glacier_ir_after_days = 30
  retention_days        = 120
  object_lock_enabled   = false

  oidc_provider_arn = module.eks.oidc_provider_arn
  namespace         = var.ocs_namespace
  service_account   = var.ocs_service_account

  allowed_vpc_endpoint_ids = [module.network.s3_vpc_endpoint_id]
}
