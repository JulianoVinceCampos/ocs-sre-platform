# Remote state in S3 with DynamoDB locking. The bucket and the table are created once per
# account by a bootstrap stack (outside this repo) with versioning, SSE-KMS and a TLS-only
# policy. The values below are examples: keep the key, override the rest at init time:
#
#   terraform init -backend-config=backend.hcl
#
# On Terraform >= 1.10, `use_lockfile = true` (S3 native locking) replaces dynamodb_table.
terraform {
  backend "s3" {
    bucket         = "example-tfstate-123456789012-sa-east-1"
    key            = "ocs-sre-platform/prod/terraform.tfstate"
    region         = "sa-east-1"
    dynamodb_table = "example-terraform-locks"
    encrypt        = true
  }
}
