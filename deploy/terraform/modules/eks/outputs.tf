output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "Kubernetes API endpoint."
  value       = module.eks.cluster_endpoint
}

output "cluster_certificate_authority_data" {
  description = "Base64 CA bundle of the API server."
  value       = module.eks.cluster_certificate_authority_data
}

output "cluster_version" {
  description = "Kubernetes version running on the control plane."
  value       = module.eks.cluster_version
}

output "oidc_provider_arn" {
  description = "IAM OIDC provider ARN, used to trust IRSA roles."
  value       = module.eks.oidc_provider_arn
}

output "cluster_security_group_id" {
  description = "Cluster security group ID."
  value       = module.eks.cluster_security_group_id
}

output "node_security_group_id" {
  description = "Node security group ID (also applies to pods under the VPC CNI)."
  value       = module.eks.node_security_group_id
}

output "secrets_kms_key_arn" {
  description = "CMK used for envelope encryption of Kubernetes Secrets."
  value       = module.eks.kms_key_arn
}

output "ebs_csi_role_arn" {
  description = "IRSA role of the EBS CSI controller."
  value       = module.ebs_csi_irsa.iam_role_arn
}
