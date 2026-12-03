output "region" {
  description = "AWS region."
  value       = var.region
}

output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "Kubernetes API endpoint (private)."
  value       = module.eks.cluster_endpoint
}

output "kubeconfig_command" {
  description = "Command that writes the kubeconfig entry for this cluster."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${module.eks.cluster_name}"
}

output "vpc_id" {
  description = "VPC ID."
  value       = module.network.vpc_id
}

output "vpc_cidr_block" {
  description = "VPC CIDR (dra.service.healthCheckCidrs in the chart)."
  value       = module.network.vpc_cidr_block
}

output "private_subnet_ids" {
  description = "Private subnets (nodes, pods, internal NLB)."
  value       = module.network.private_subnet_ids
}

output "nat_public_ips" {
  description = "NAT egress IPs."
  value       = module.network.nat_public_ips
}

output "flow_log_destination_arn" {
  description = "CloudWatch Logs group with the VPC Flow Logs."
  value       = module.network.flow_log_destination_arn
}

output "cdr_bucket_name" {
  description = "CDR/ledger archive bucket."
  value       = module.cdr_archive.bucket_name
}

output "cdr_writer_role_arn" {
  description = "IRSA role for the OCS ServiceAccount."
  value       = module.cdr_archive.writer_role_arn
}

output "helm_values" {
  description = "Infrastructure-derived values for deploy/helm/ocs (terraform output -raw helm_values > infra-values.yaml)."
  value = yamlencode({
    ocs = {
      nodeSelector = { workload = "charging" }
      tolerations = [
        for t in [{ key = "workload", operator = "Equal", value = "charging", effect = "NoSchedule" }] : t
        if var.charging_node_group.taint
      ]
      serviceAccount = {
        name        = var.ocs_service_account
        annotations = { "eks.amazonaws.com/role-arn" = module.cdr_archive.writer_role_arn }
      }
    }
    dra = {
      clientCidrs  = var.diameter_client_cidrs
      nodeSelector = { workload = "charging" }
      tolerations = [
        for t in [{ key = "workload", operator = "Equal", value = "charging", effect = "NoSchedule" }] : t
        if var.charging_node_group.taint
      ]
      service = {
        healthCheckCidrs = [module.network.vpc_cidr_block]
      }
    }
  })
}
