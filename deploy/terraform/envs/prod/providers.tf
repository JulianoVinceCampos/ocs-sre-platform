provider "aws" {
  region = var.region

  # A prod plan run with credentials of another account fails before touching anything.
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      project       = var.project
      environment   = local.environment
      owner         = var.owner
      "cost-center" = var.cost_center
      "managed-by"  = "terraform"
    }
  }
}
