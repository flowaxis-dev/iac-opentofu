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

variable "repository_id" {
  type = string
}

variable "admin_arns" {
  type = list(string)
}

variable "trust_anchor_arn" {
  type = string
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.target_account]
}

module "backup" {
  source           = "../../../modules/protected-bucket"
  prefix           = "example"
  app              = "example-backup"
  bucket           = "example-backup-${var.target_account}"
  account_id       = var.target_account
  repository_id    = var.repository_id
  admin_arns       = var.admin_arns
  trust_anchor_arn = var.trust_anchor_arn
  certificate_cn   = "backup.example.com"
  retention_days   = 30
  expiration_days  = { "daily/" = 35, "monthly/" = 400 }
}

output "backup" {
  value = module.backup
}
