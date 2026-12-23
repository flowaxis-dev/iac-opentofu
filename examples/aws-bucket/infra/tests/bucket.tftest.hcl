mock_provider "aws" {}

variables {
  bucket_name = "flowaxis-example-bucket"
}

run "plans_bucket" {
  command = plan

  assert {
    condition     = aws_s3_bucket.this.bucket == var.bucket_name
    error_message = "bucket name was not applied"
  }
}
