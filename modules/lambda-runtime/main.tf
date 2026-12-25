# One Lambda function from a published ZIP, with its log group. The caller owns the runtime role.
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.100.0, < 7.0.0"
    }
  }
}

variable "name" {
  type = string
}

variable "role_arn" {
  type = string
}

variable "artifact" {
  description = "Receipt from the lambda-publish workflow."
  type = object({
    bucket        = string
    key           = string
    version_id    = string
    sha256_base64 = string
  })
  validation {
    condition     = can(regex("^[A-Za-z0-9+/]{43}=$", var.artifact.sha256_base64)) && !contains(["", "null"], var.artifact.version_id)
    error_message = "Use a receipt with a SHA-256 digest and a versioned object."
  }
}

variable "concurrency" {
  description = "Reserved concurrency. Zero creates the function switched off."
  type        = number
  default     = 0
}

variable "memory_mb" {
  type    = number
  default = 512
}

variable "timeout" {
  type    = number
  default = 30
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "environment" {
  type    = map(string)
  default = {}
}

variable "layers" {
  type    = list(string)
  default = []
}

variable "tags" {
  type    = map(string)
  default = {}
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_lambda_function" "this" {
  function_name                  = var.name
  role                           = var.role_arn
  s3_bucket                      = var.artifact.bucket
  s3_key                         = var.artifact.key
  s3_object_version              = var.artifact.version_id
  source_code_hash               = var.artifact.sha256_base64
  architectures                  = ["arm64"]
  handler                        = "bootstrap"
  runtime                        = "provided.al2023"
  memory_size                    = var.memory_mb
  timeout                        = var.timeout
  layers                         = var.layers
  publish                        = true
  reserved_concurrent_executions = var.concurrency
  tags                           = var.tags

  environment {
    variables = var.environment
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.this.name
  }
}

resource "aws_lambda_function_recursion_config" "this" {
  function_name  = aws_lambda_function.this.function_name
  recursive_loop = "Terminate"
}

output "function_name" {
  value = aws_lambda_function.this.function_name
}

output "function_arn" {
  value = aws_lambda_function.this.arn
}

output "version" {
  value = aws_lambda_function.this.version
}
