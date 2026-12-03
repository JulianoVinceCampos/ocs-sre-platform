data "aws_region" "current" {}

data "aws_partition" "current" {}

locals {
  bucket_arn  = "arn:${data.aws_partition.current.partition}:s3:::${var.bucket_name}"
  objects_arn = "${local.bucket_arn}/${var.object_prefix}*"
}

# ---------------------------------------------------------------------------------------
# Encryption key
# ---------------------------------------------------------------------------------------

# Customer-managed key: usage is auditable in CloudTrail per principal and can be revoked
# independently of the bucket policy. The default key policy delegates to IAM; only the
# writer role below (and account administrators) get kms:GenerateDataKey/Decrypt.
resource "aws_kms_key" "this" {
  description             = "CDR and ledger archive (${var.bucket_name})"
  enable_key_rotation     = true
  deletion_window_in_days = var.kms_deletion_window_days

  tags = var.tags
}

resource "aws_kms_alias" "this" {
  name          = "alias/${var.name}-cdr-archive"
  target_key_id = aws_kms_key.this.key_id
}

# ---------------------------------------------------------------------------------------
# Bucket
# ---------------------------------------------------------------------------------------

resource "aws_s3_bucket" "this" {
  bucket = var.bucket_name

  # Object Lock can only be chosen here; flipping it later replaces the bucket.
  object_lock_enabled = var.object_lock_enabled

  # Billing records: a destroy must never empty the bucket.
  force_destroy = false

  tags = var.tags
}

resource "aws_s3_bucket_ownership_controls" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  bucket = aws_s3_bucket.this.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.this.arn
    }
    # One data key per bucket instead of per object: cuts KMS requests (and cost) for a
    # high rate of small CDR files.
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_object_lock_configuration" "this" {
  count = var.object_lock_enabled ? 1 : 0

  bucket = aws_s3_bucket.this.id

  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = var.object_lock_days
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]

  lifecycle {
    precondition {
      condition     = var.object_lock_days <= var.retention_days
      error_message = "object_lock_days must not exceed retention_days: locked versions would outlive the retention policy."
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    id     = "archive-tiering-and-retention"
    status = "Enabled"

    filter {
      prefix = var.object_prefix
    }

    transition {
      days          = var.glacier_ir_after_days
      storage_class = "GLACIER_IR"
    }

    expiration {
      days = var.retention_days
    }

    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_version_expiration_days
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  # Versioned bucket: expiration leaves delete markers behind; drop them once no version
  # remains under them.
  rule {
    id     = "expired-delete-markers"
    status = "Enabled"

    filter {
      prefix = var.object_prefix
    }

    expiration {
      expired_object_delete_marker = true
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]

  lifecycle {
    precondition {
      condition     = var.retention_days >= var.glacier_ir_after_days + 90
      error_message = "retention_days must be at least glacier_ir_after_days + 90: GLACIER_IR bills a 90-day minimum, expiring earlier only adds an early-deletion charge."
    }
  }
}

data "aws_iam_policy_document" "bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.this.arn, "${aws_s3_bucket.this.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  statement {
    sid       = "DenyTlsBelow12"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.this.arn, "${aws_s3_bucket.this.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "NumericLessThan"
      variable = "s3:TlsVersion"
      values   = ["1.2"]
    }
  }

  # Objects may be written without encryption headers (the bucket default applies) but
  # never with another algorithm or another key.
  statement {
    sid       = "DenyOtherEncryption"
    effect    = "Deny"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.this.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "StringNotEqualsIfExists"
      variable = "s3:x-amz-server-side-encryption"
      values   = ["aws:kms"]
    }
  }

  statement {
    sid       = "DenyOtherKmsKey"
    effect    = "Deny"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.this.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "StringNotEqualsIfExists"
      variable = "s3:x-amz-server-side-encryption-aws-kms-key-id"
      values   = [aws_kms_key.this.arn]
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  bucket = aws_s3_bucket.this.id
  policy = data.aws_iam_policy_document.bucket.json

  depends_on = [aws_s3_bucket_public_access_block.this]
}

# ---------------------------------------------------------------------------------------
# Writer role (IRSA) for the OCS ServiceAccount
# ---------------------------------------------------------------------------------------

data "aws_iam_policy_document" "writer" {
  # Write-only and prefix-scoped: no read, list or delete. A compromised OCS pod cannot
  # exfiltrate or erase the archive, only add objects (and versioning keeps overwrites).
  statement {
    sid       = "PutArchiveObjects"
    actions   = ["s3:PutObject"]
    resources = [local.objects_arn]

    dynamic "condition" {
      for_each = length(var.allowed_vpc_endpoint_ids) > 0 ? [var.allowed_vpc_endpoint_ids] : []
      content {
        test     = "StringEquals"
        variable = "aws:SourceVpce"
        values   = condition.value
      }
    }
  }

  # GenerateDataKey for single-part uploads, Decrypt for multipart completion. Restricted
  # to calls made by S3 on behalf of this bucket (bucket key: context = bucket ARN).
  statement {
    sid       = "UseArchiveKeyThroughS3"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [aws_kms_key.this.arn]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${data.aws_region.current.name}.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [local.bucket_arn]
    }
  }
}

resource "aws_iam_policy" "writer" {
  name_prefix = "${var.name}-cdr-writer-"
  description = "Write-only access of the OCS pods to ${var.bucket_name}/${var.object_prefix}"
  policy      = data.aws_iam_policy_document.writer.json

  tags = var.tags
}

module "writer_irsa" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 6.11"

  role_name        = "${var.name}-cdr-writer"
  role_description = "OCS pods (${var.namespace}/${var.service_account}) writing CDR/ledger archives"

  role_policy_arns = {
    cdr_archive = aws_iam_policy.writer.arn
  }

  oidc_providers = {
    this = {
      provider_arn               = var.oidc_provider_arn
      namespace_service_accounts = ["${var.namespace}:${var.service_account}"]
    }
  }

  tags = var.tags
}
