mock_provider "aws" {
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111111111111:role/example-example-api-runtime" }
  }
}

variables {
  encryption_passphrase = "synthetic-passphrase-for-offline-tests"
  target_account        = "111111111111"
  artifact = {
    bucket        = "example-artifacts-111111111111-us-east-1"
    key           = "repository_id:123/47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU.zip"
    version_id    = "synthetic-version"
    sha256_base64 = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="
  }
}

run "starts_switched_off_with_a_boundary" {
  command = plan

  assert {
    condition     = module.runtime.function_name == "example-api" && var.concurrency == 0
    error_message = "the function must start with zero concurrency"
  }
  assert {
    condition     = aws_iam_role.runtime.permissions_boundary == "arn:aws:iam::111111111111:policy/example-runtime-ceiling" && aws_iam_role.runtime.tags["flowaxis:app"] == "example-api"
    error_message = "the runtime role must carry the boundary and the application tag"
  }
}
