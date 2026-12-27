terraform {
  required_version = "= 1.11.8"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.23"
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

# Both come from the workflow: the receipt of site-publish.yml and the origin access control of the prefix.
variable "artifact" {
  type = object({
    bucket        = string
    key           = string
    version_id    = string
    sha256_base64 = string
  })
}

variable "site_access_control" {
  type = string
}

variable "api_id" {
  description = "HTTP API of another application of the prefix."
  type        = string
}

# A new domain takes two deploys. The first one, without domain_ready, requests the certificate. Then create the DNS record
# of the output certificate_records where the zone is, wait until ACM issues the certificate, and set domain_ready.
variable "domain" {
  type    = string
  default = null
}

variable "domain_ready" {
  type    = bool
  default = false
}

# For an environment that is not public. Use a long random token of letters and digits, and give only its SHA-256 here.
variable "access_token_sha256" {
  type    = string
  default = null
  validation {
    condition     = var.access_token_sha256 == null || can(regex("^[0-9a-f]{64}$", var.access_token_sha256))
    error_message = "Use the SHA-256 of the token in lowercase hexadecimal."
  }
}

provider "aws" {
  region              = "sa-east-1"
  allowed_account_ids = [var.target_account]
}

data "aws_apigatewayv2_api" "shared" {
  api_id = var.api_id
}

resource "aws_acm_certificate" "site" {
  count             = var.domain == null ? 0 : 1
  region            = "us-east-1" # CloudFront reads certificates only there
  domain_name       = var.domain
  validation_method = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

module "site" {
  source            = "../../../modules/static-site"
  prefix            = "example"
  app               = "example-web"
  account_id        = var.target_account
  artifact          = var.artifact
  access_control_id = var.site_access_control
  fallback          = "index.csr.html"
  pages             = ["/legal/terms"]

  content_security_policy = "default-src 'self'; frame-ancestors 'none'"

  # The API receives the whole path, such as /shop/api/orders.
  api_routes = [
    { path = "/shop/api/*", domain_name = trimprefix(data.aws_apigatewayv2_api.shared.api_endpoint, "https://") },
    { path = "/shop/auth/*", domain_name = trimprefix(data.aws_apigatewayv2_api.shared.api_endpoint, "https://") },
  ]

  viewer_request_prelude = var.access_token_sha256 == null ? null : templatefile("${path.module}/gate.js.tftpl", { sha256 = var.access_token_sha256 })
  redirects              = { "/terms" = "/legal/terms" }

  aliases         = var.domain_ready ? [var.domain] : []
  certificate_arn = var.domain_ready ? aws_acm_certificate.site[0].arn : null
}

# The deploy workflow needs an output with this name.
output "site" {
  value = module.site.site
}

output "domain_name" {
  value = module.site.domain_name
}

output "certificate_records" {
  value = one(aws_acm_certificate.site[*].domain_validation_options)
}
