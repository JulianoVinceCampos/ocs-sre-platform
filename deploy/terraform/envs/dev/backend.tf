# Remote state in S3 with DynamoDB locking; separate key (and ideally a separate account)
# from prod. Example values: override at init time with -backend-config=backend.hcl.
# On Terraform >= 1.10, `use_lockfile = true` (S3 native locking) replaces dynamodb_table.
terraform {
  backend "s3" {
    bucket         = "example-tfstate-210987654321-sa-east-1"
    key            = "ocs-sre-platform/dev/terraform.tfstate"
    region         = "sa-east-1"
    dynamodb_table = "example-terraform-locks"
    encrypt        = true
  }
}
