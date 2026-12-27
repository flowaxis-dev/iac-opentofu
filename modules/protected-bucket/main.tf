# A bucket that keeps what a machine outside AWS writes. The machine enters with a certificate and can only add objects:
# it cannot read, overwrite or delete them. An administrator creates the trust anchor with trust-anchor.yaml of bootstrap.
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.23.0, < 7.0.0"
    }
  }
}

variable "prefix" {
  description = "Prefix of the <Prefix>-access stack."
  type        = string
}

variable "app" {
  description = "Value of flowaxis:app. The role is <prefix>-<app>-writer."
  type        = string
}

variable "bucket" {
  type = string
  validation {
    condition     = startswith(var.bucket, "${var.prefix}-")
    error_message = "The name must start with the prefix, or the Apply role cannot create the bucket."
  }
}

variable "account_id" {
  type = string
}

variable "repository_id" {
  description = "Numeric ID of this repository. Only its pipeline may change the settings of the bucket."
  type        = string
  validation {
    condition     = can(regex("^[1-9][0-9]{0,19}$", var.repository_id))
    error_message = "Use the numeric ID of the repository."
  }
}

variable "admin_arns" {
  description = "Whole ARNs of the roles or users that may read, restore and, when needed, lift the retention."
  type        = list(string)
  validation {
    condition     = length(var.admin_arns) > 0 && alltrue([for arn in var.admin_arns : can(regex("^arn:aws:iam::[0-9]{12}:(role|user)/[^*?]+$", arn))])
    error_message = "Name at least one role or user by its whole ARN, without wildcards."
  }
}

variable "retention_days" {
  description = "Days in which nobody but an administrator deletes a version."
  type        = number
  validation {
    condition     = var.retention_days >= 1 && floor(var.retention_days) == var.retention_days
    error_message = "Use at least one whole day."
  }
}

variable "expiration_days" {
  description = "Days until the objects below each key prefix expire. The machine writes only below these."
  type        = map(number)
  validation {
    condition     = length(var.expiration_days) > 0 && alltrue([for key, days in var.expiration_days : can(regex("^[A-Za-z0-9][A-Za-z0-9/_.-]*/$", key)) && days >= var.retention_days])
    error_message = "Each key prefix ends in / and expires no earlier than the retention."
  }
}

variable "trust_anchor_arn" {
  description = "TrustAnchorArn output of the <Prefix>-anchor-<Name> stack."
  type        = string
}

variable "certificate_cn" {
  description = "Common name in the certificate of the machine."
  type        = string
  validation {
    condition     = can(regex("^[^*?]+$", var.certificate_cn))
    error_message = "Use the whole common name."
  }
}

locals {
  bucket_arn = "arn:aws:s3:::${var.bucket}"
  everything = [local.bucket_arn, "${local.bucket_arn}/*"]
  writer     = "arn:aws:iam::${var.account_id}:role/${var.prefix}-${var.app}-writer"
  pipeline   = [for name in ["plan", "apply"] : "arn:aws:iam::${var.account_id}:role/${var.prefix}-${name}"]
}

resource "aws_s3_bucket" "this" {
  bucket              = var.bucket
  object_lock_enabled = true
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.bucket
  versioning_configuration {
    status = "Enabled"
  }
}

# GOVERNANCE is fixed: COMPLIANCE cannot be undone by anybody, and the control step refuses it.
resource "aws_s3_bucket_object_lock_configuration" "this" {
  bucket = aws_s3_bucket_versioning.this.bucket
  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = var.retention_days
    }
  }
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.bucket
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Expiring an object only hides it. The version goes away one day later, and never before the end of its retention.
resource "aws_s3_bucket_lifecycle_configuration" "this" {
  bucket = aws_s3_bucket_versioning.this.bucket
  dynamic "rule" {
    for_each = var.expiration_days
    content {
      id     = "expire-${rule.key}"
      status = "Enabled"
      filter {
        prefix = rule.key
      }
      expiration {
        days = rule.value
      }
      noncurrent_version_expiration {
        noncurrent_days = 1
      }
    }
  }
  rule {
    id     = "clean"
    status = "Enabled"
    filter {
      prefix = ""
    }
    expiration {
      expired_object_delete_marker = true
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  bucket = aws_s3_bucket.this.bucket
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "TlsOnly"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = local.everything
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "NobodyElse"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = local.everything
        Condition = { StringNotEquals = { "aws:PrincipalArn" = concat([local.writer], local.pipeline, var.admin_arns) } }
      },
      # Every repository shares these two roles, and the subject of the token says which one is running.
      {
        Sid       = "NoOtherRepository"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = local.everything
        Condition = {
          StringEquals    = { "aws:PrincipalArn" = local.pipeline }
          StringNotEquals = { "token.actions.githubusercontent.com:sub" = "repository_id:${var.repository_id}" }
        }
      },
      {
        Sid       = "ThePipelineChangesSettingsOnly"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = "${local.bucket_arn}/*"
        Condition = { StringEquals = { "aws:PrincipalArn" = local.pipeline } }
      },
      {
        Sid       = "TheWriterOnlyWrites"
        Effect    = "Deny"
        Principal = "*"
        NotAction = ["s3:AbortMultipartUpload", "s3:PutObject"]
        Resource  = local.everything
        Condition = { StringEquals = { "aws:PrincipalArn" = local.writer } }
      },
      # The calls that start a multipart upload and send its parts accept no such header, and create no object.
      {
        Sid       = "NeverOverwrite"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${local.bucket_arn}/*"
        Condition = {
          Null         = { "s3:if-none-match" = "true" }
          BoolIfExists = { "s3:ObjectCreationOperation" = "true" }
        }
      },
    ]
  })
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role" "writer" {
  name                 = "${var.prefix}-${var.app}-writer"
  permissions_boundary = "arn:aws:iam::${var.account_id}:policy/${var.prefix}-runtime-ceiling"
  tags                 = { "flowaxis:app" = var.app }
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = ["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"]
      Principal = { Service = "rolesanywhere.amazonaws.com" }
      Condition = {
        ArnEquals    = { "aws:SourceArn" = var.trust_anchor_arn }
        StringEquals = { "aws:PrincipalTag/x509Subject/CN" = var.certificate_cn }
      }
    }]
  })
}

resource "aws_iam_role_policy" "write" {
  name = "write"
  role = aws_iam_role.writer.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:AbortMultipartUpload", "s3:PutObject"]
      Resource = [for key in keys(var.expiration_days) : "${local.bucket_arn}/${key}*"]
    }]
  })
}

resource "aws_rolesanywhere_profile" "writer" {
  name             = aws_iam_role.writer.name
  enabled          = true
  duration_seconds = 3600
  role_arns        = [aws_iam_role.writer.arn]
}

# What aws_signing_helper needs on the machine, besides its certificate and key.
output "trust_anchor_arn" {
  value = var.trust_anchor_arn
}

output "profile_arn" {
  value = aws_rolesanywhere_profile.writer.arn
}

output "role_arn" {
  value = aws_iam_role.writer.arn
}

output "bucket" {
  value = aws_s3_bucket.this.bucket
}
