output "vpc_id" {
  description = "VPC ID."
  value       = module.vpc.vpc_id
}

output "vpc_cidr_block" {
  description = "VPC CIDR. Source of the NLB health checks: feed it to the chart as dra.service.healthCheckCidrs."
  value       = module.vpc.vpc_cidr_block
}

output "azs" {
  description = "Availability Zones in use."
  value       = local.azs
}

output "private_subnet_ids" {
  description = "Private subnets (nodes, pods, internal NLB)."
  value       = module.vpc.private_subnets
}

output "public_subnet_ids" {
  description = "Public subnets (NAT gateways)."
  value       = module.vpc.public_subnets
}

output "intra_subnet_ids" {
  description = "Intra subnets (EKS control-plane ENIs)."
  value       = module.vpc.intra_subnets
}

output "private_route_table_ids" {
  description = "Route tables of the private subnets."
  value       = module.vpc.private_route_table_ids
}

output "nat_public_ips" {
  description = "Egress IPs of the NAT gateways (allow-list them at external partners)."
  value       = module.vpc.nat_public_ips
}

output "flow_log_id" {
  description = "VPC Flow Log ID."
  value       = module.vpc.vpc_flow_log_id
}

output "flow_log_destination_arn" {
  description = "CloudWatch Logs group receiving the VPC Flow Logs."
  value       = module.vpc.vpc_flow_log_destination_arn
}

output "s3_vpc_endpoint_id" {
  description = "S3 gateway endpoint ID (usable in aws:SourceVpce conditions)."
  value       = aws_vpc_endpoint.s3.id
}

output "s3_prefix_list_id" {
  description = "Managed prefix list of S3 in this region (security group egress rules)."
  value       = aws_vpc_endpoint.s3.prefix_list_id
}

output "transit_gateway_attachment_id" {
  description = "Transit Gateway VPC attachment ID, null when no TGW was given."
  value       = one(aws_ec2_transit_gateway_vpc_attachment.core[*].id)
}
