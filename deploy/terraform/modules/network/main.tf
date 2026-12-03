data "aws_availability_zones" "available" {
  state = "available"

  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

data "aws_region" "current" {}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, var.az_count)

  # Layout for a /16 (e.g. 10.40.0.0/16):
  #   private /20 per AZ  10.40.0.0/20, 10.40.16.0/20, 10.40.32.0/20  nodes, pods (VPC CNI), internal NLB
  #   public  /24 per AZ  10.40.48.0/24 ..                            NAT gateways only
  #   intra   /24 per AZ  10.40.52.0/24 ..                            EKS control-plane ENIs, no internet route
  private_subnets = [for i in range(var.az_count) : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets  = [for i in range(var.az_count) : cidrsubnet(var.vpc_cidr, 8, 48 + i)]
  intra_subnets   = [for i in range(var.az_count) : cidrsubnet(var.vpc_cidr, 8, 52 + i)]

  # Version 5 fields on top of the default format: tcp-flags exposes SYN/RST patterns of
  # Diameter peers (refused vs filtered), pkt-srcaddr/pkt-dstaddr show the real endpoints
  # behind the NLB, flow-direction and traffic-path tell ingress from the TGW vs egress via NAT.
  flow_log_fields = [
    "version", "account-id", "interface-id", "srcaddr", "dstaddr", "srcport", "dstport",
    "protocol", "packets", "bytes", "start", "end", "action", "log-status",
    "vpc-id", "subnet-id", "az-id", "tcp-flags", "pkt-srcaddr", "pkt-dstaddr",
    "flow-direction", "traffic-path",
  ]
  flow_log_format = join(" ", [for f in local.flow_log_fields : "$${${f}}"])
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.16"

  name = var.name
  cidr = var.vpc_cidr
  azs  = local.azs

  private_subnets = local.private_subnets
  public_subnets  = local.public_subnets
  intra_subnets   = local.intra_subnets

  enable_nat_gateway     = true
  single_nat_gateway     = var.single_nat_gateway
  one_nat_gateway_per_az = !var.single_nat_gateway

  enable_dns_hostnames = true
  enable_dns_support   = true

  # The default security group ends up with no rules: nothing can be attached to it by
  # accident and still get traffic.
  manage_default_security_group  = true
  default_security_group_ingress = []
  default_security_group_egress  = []

  enable_flow_log                                 = true
  create_flow_log_cloudwatch_log_group            = true
  create_flow_log_cloudwatch_iam_role             = true
  flow_log_traffic_type                           = "ALL"
  flow_log_max_aggregation_interval               = 60
  flow_log_log_format                             = local.flow_log_format
  flow_log_cloudwatch_log_group_retention_in_days = var.flow_log_retention_days
  flow_log_cloudwatch_log_group_kms_key_id        = var.flow_log_kms_key_arn

  # Subnet discovery for the AWS Load Balancer Controller (internal NLB of the DRA lands in
  # the private subnets) and for Karpenter.
  public_subnet_tags = {
    "kubernetes.io/role/elb" = "1"
  }
  private_subnet_tags = {
    "kubernetes.io/role/internal-elb" = "1"
    "karpenter.sh/discovery"          = var.cluster_name
  }

  tags = var.tags
}

# Gateway endpoint: free, keeps ECR layer pulls (EKS add-on images) and CDR archive uploads
# off the NAT gateways (per-GB processing charge) and lets IAM/bucket policies pin access to
# aws:SourceVpce.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.name}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = concat(module.vpc.private_route_table_ids, module.vpc.intra_route_table_ids)

  tags = merge(var.tags, { Name = "${var.name}-s3" })
}

# Core-network signalling path: Direct Connect / peering -> Transit Gateway -> this VPC.
# The TGW route tables (association, propagation) belong to the network account that owns
# the TGW and are out of scope here.
resource "aws_ec2_transit_gateway_vpc_attachment" "core" {
  count = var.transit_gateway_id == null ? 0 : 1

  transit_gateway_id = var.transit_gateway_id
  vpc_id             = module.vpc.vpc_id
  subnet_ids         = module.vpc.private_subnets
  dns_support        = "enable"

  tags = merge(var.tags, { Name = "${var.name}-core-network" })
}

# Return path to the PGW/SMF: with client IP preservation on the NLB the DRA pods answer the
# real client address, so the private subnets need a route to it through the TGW.
resource "aws_route" "core_network" {
  for_each = var.transit_gateway_id == null ? {} : {
    for pair in setproduct(range(length(module.vpc.private_route_table_ids)), var.core_network_cidrs) :
    "${pair[0]}:${pair[1]}" => { route_table_index = pair[0], cidr = pair[1] }
  }

  route_table_id         = module.vpc.private_route_table_ids[each.value.route_table_index]
  destination_cidr_block = each.value.cidr
  transit_gateway_id     = var.transit_gateway_id

  depends_on = [aws_ec2_transit_gateway_vpc_attachment.core]
}
