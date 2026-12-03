output "bucket_name" {
  description = "Archive bucket name."
  value       = aws_s3_bucket.this.id
}

output "bucket_arn" {
  description = "Archive bucket ARN."
  value       = aws_s3_bucket.this.arn
}

output "object_prefix" {
  description = "Key prefix writable by the OCS."
  value       = var.object_prefix
}

output "kms_key_arn" {
  description = "CMK encrypting the archive."
  value       = aws_kms_key.this.arn
}

output "writer_role_arn" {
  description = "IRSA role for the OCS ServiceAccount (annotation eks.amazonaws.com/role-arn)."
  value       = module.writer_irsa.iam_role_arn
}
