terraform {
  required_version = "= 1.11.8"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 5.100.0"
    }
  }

  # Bucket, key and region come from the deploy workflow.
  backend "s3" {}

  encryption {
    key_provider "pbkdf2" "main" {
      passphrase = var.encryption_passphrase
    }
    method "aes_gcm" "main" {
      keys = key_provider.pbkdf2.main
    }
    state {
      method   = method.aes_gcm.main
      enforced = true
    }
    plan {
      method   = method.aes_gcm.main
      enforced = true
    }
  }
}

variable "encryption_passphrase" {
  type      = string
  sensitive = true
  ephemeral = true
}

variable "target_account" {
  type = string
}

variable "artifact" {
  type = object({
    bucket        = string
    key           = string
    version_id    = string
    sha256_base64 = string
  })
}

variable "concurrency" {
  type    = number
  default = 0
}

locals {
  prefix = "example"
  app    = "example-api"
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.target_account]
}

# The boundary comes from the <prefix>-access stack of flowaxis-dev/bootstrap. It reads the tag flowaxis:app of this role,
# and without the tag it allows nothing. The workflow adds the tags flowaxis:repo and flowaxis:prefix to every resource. Applications that use SSM parameters also need the tags flowaxis:parameters and, for
# the one parameter that the function overwrites, flowaxis:writable. Access stacks before v7 have only <prefix>-<app>-boundary.
resource "aws_iam_role" "runtime" {
  name                 = "${local.prefix}-${local.app}-runtime"
  permissions_boundary = "arn:aws:iam::${var.target_account}:policy/${local.prefix}-runtime-ceiling"
  tags                 = { "flowaxis:app" = local.app }
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "logs" {
  name = "logs"
  role = aws_iam_role.runtime.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "arn:aws:logs:us-east-1:${var.target_account}:log-group:/aws/lambda/${local.app}:log-stream:*"
    }]
  })
}

module "runtime" {
  source      = "../../../modules/lambda-runtime"
  name        = local.app
  role_arn    = aws_iam_role.runtime.arn
  artifact    = var.artifact
  concurrency = var.concurrency
  depends_on  = [aws_iam_role_policy.logs]
}

resource "aws_lambda_alias" "live" {
  name             = "live"
  function_name    = module.runtime.function_name
  function_version = module.runtime.version
}
