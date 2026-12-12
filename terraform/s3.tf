# Bucket the platform-docs repository's CI syncs Markdown into; the ingestion job reads it.

resource "aws_s3_bucket" "docs" {
  bucket = "${local.name}-docs-${local.account_id}"
}

resource "aws_s3_bucket_public_access_block" "docs" {
  bucket                  = aws_s3_bucket.docs.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "docs" {
  bucket = aws_s3_bucket.docs.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "docs" {
  bucket = aws_s3_bucket.docs.id

  versioning_configuration {
    status = "Enabled"
  }
}

data "aws_iam_policy_document" "docs_bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.docs.arn, "${aws_s3_bucket.docs.arn}/*"]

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

  dynamic "statement" {
    # Only added when a docs sync role is configured.
    for_each = length(var.docs_sync_principal_arns) > 0 ? [1] : []

    content {
      sid       = "AllowDocsSync"
      effect    = "Allow"
      actions   = ["s3:ListBucket", "s3:PutObject", "s3:DeleteObject"]
      resources = [aws_s3_bucket.docs.arn, "${aws_s3_bucket.docs.arn}/platform-docs/*"]

      principals {
        type        = "AWS"
        identifiers = var.docs_sync_principal_arns
      }
    }
  }
}

resource "aws_s3_bucket_policy" "docs" {
  bucket = aws_s3_bucket.docs.id
  policy = data.aws_iam_policy_document.docs_bucket.json
}
