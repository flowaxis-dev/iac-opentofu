mock_provider "aws" {
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111111111111:role/example-example-backup-writer" }
  }
}

variables {
  encryption_passphrase = "synthetic-passphrase-for-offline-tests"
  target_account        = "111111111111"
  repository_id         = "123"
  admin_arns            = ["arn:aws:iam::111111111111:role/example-admin"]
  trust_anchor_arn      = "arn:aws:rolesanywhere:us-east-1:111111111111:trust-anchor/00000000-0000-0000-0000-000000000001"

  # Only for the runs below that plan the module by itself.
  prefix          = "example"
  app             = "example-backup"
  bucket          = "example-backup-111111111111"
  account_id      = "111111111111"
  certificate_cn  = "backup.example.com"
  retention_days  = 30
  expiration_days = { "daily/" = 35 }
}

run "plans_a_protected_bucket" {
  command = plan

  assert {
    condition     = output.backup.bucket == "example-backup-111111111111" && output.backup.trust_anchor_arn == var.trust_anchor_arn
    error_message = "the outputs must have what the machine needs"
  }
}

run "protects_what_is_written" {
  command = plan
  module {
    source = "../../../modules/protected-bucket"
  }

  assert {
    condition     = aws_s3_bucket.this.object_lock_enabled && aws_s3_bucket_versioning.this.versioning_configuration[0].status == "Enabled"
    error_message = "the bucket needs Object Lock and versions"
  }
  assert {
    condition     = aws_s3_bucket_object_lock_configuration.this.rule[0].default_retention[0].mode == "GOVERNANCE" && aws_s3_bucket_object_lock_configuration.this.rule[0].default_retention[0].days == 30
    error_message = "the retention must be GOVERNANCE for the days of the input"
  }
  assert {
    condition     = alltrue([for item in jsondecode(aws_s3_bucket_policy.this.policy).Statement : item.Effect == "Deny" && item.Principal == "*"])
    error_message = "the bucket policy only denies"
  }
  assert {
    condition = one([for item in jsondecode(aws_s3_bucket_policy.this.policy).Statement : item.Condition.StringNotEquals["aws:PrincipalArn"] if item.Sid == "NobodyElse"]) == [
      "arn:aws:iam::111111111111:role/example-example-backup-writer", "arn:aws:iam::111111111111:role/example-plan",
      "arn:aws:iam::111111111111:role/example-apply", "arn:aws:iam::111111111111:role/example-admin",
    ]
    error_message = "only the writer, the pipeline and the administrators reach the bucket"
  }
  assert {
    condition     = one([for item in jsondecode(aws_s3_bucket_policy.this.policy).Statement : item.Condition.StringNotEquals["token.actions.githubusercontent.com:sub"] if item.Sid == "NoOtherRepository"]) == "repository_id:123"
    error_message = "the pipeline of another repository must stay out"
  }
  assert {
    condition     = one([for item in jsondecode(aws_s3_bucket_policy.this.policy).Statement : item.NotAction if item.Sid == "TheWriterOnlyWrites"]) == ["s3:AbortMultipartUpload", "s3:PutObject"]
    error_message = "the machine must only write"
  }
  assert {
    condition     = jsondecode(aws_iam_role.writer.assume_role_policy).Statement[0].Condition == { ArnEquals = { "aws:SourceArn" = var.trust_anchor_arn }, StringEquals = { "aws:PrincipalTag/x509Subject/CN" = "backup.example.com" } }
    error_message = "the role must name its anchor and its certificate"
  }
}

run "refuses_an_expiration_before_the_retention" {
  command = plan
  module {
    source = "../../../modules/protected-bucket"
  }
  variables {
    expiration_days = { "daily/" = 7 }
  }
  expect_failures = [var.expiration_days]
}

run "refuses_open_names" {
  command = plan
  module {
    source = "../../../modules/protected-bucket"
  }
  variables {
    admin_arns     = ["arn:aws:iam::111111111111:role/*"]
    certificate_cn = "*"
    bucket         = "other-backup"
  }
  expect_failures = [var.admin_arns, var.certificate_cn, var.bucket]
}
