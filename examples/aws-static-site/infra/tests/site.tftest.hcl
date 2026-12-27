mock_provider "aws" {
  mock_data "aws_apigatewayv2_api" {
    defaults = { api_endpoint = "https://abc123.execute-api.sa-east-1.amazonaws.com" }
  }
  mock_resource "aws_acm_certificate" {
    defaults = { arn = "arn:aws:acm:us-east-1:111111111111:certificate/11111111-1111-1111-1111-111111111111" }
  }
  mock_resource "aws_cloudfront_function" {
    defaults = { arn = "arn:aws:cloudfront::111111111111:function/example" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = { arn = "arn:aws:cloudfront::111111111111:distribution/E1", domain_name = "d1.cloudfront.net" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::example-example-web-site-111111111111", bucket_regional_domain_name = "example-example-web-site-111111111111.s3.sa-east-1.amazonaws.com" }
  }
}

variables {
  encryption_passphrase = "synthetic-passphrase-for-offline-tests"
  target_account        = "111111111111"
  site_access_control   = "E2SYNTHETIC"
  api_id                = "abc123"
  artifact = {
    bucket        = "example-artifacts-111111111111-sa-east-1"
    key           = "repository_id:123/47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU.zip"
    version_id    = "synthetic-version"
    sha256_base64 = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="
  }
}

run "the_site_is_private_and_the_function_picks_the_version" {
  # Applies to the mocks only, so that computed values are known.
  command = apply

  assert {
    condition     = output.site.bucket == "example-example-web-site-111111111111" && output.site.release == "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"
    error_message = "the deploy workflow needs the bucket and the version"
  }
  assert {
    condition     = output.site.files == tolist(["index.csr.html", "legal/terms/index.html"]) && output.site.artifact == var.artifact
    error_message = "the deploy workflow needs the files that must exist and the receipt"
  }
  assert {
    condition     = output.certificate_records == null
    error_message = "no certificate without a domain"
  }
}

run "a_new_domain_waits_for_its_certificate" {
  command = plan
  variables {
    domain = "www.example.com"
  }
  assert {
    condition     = aws_acm_certificate.site[0].region == "us-east-1"
    error_message = "the certificate must be in us-east-1"
  }
}

run "an_issued_certificate_turns_the_domain_on" {
  command = apply
  variables {
    domain       = "www.example.com"
    domain_ready = true
  }
  assert {
    condition     = output.domain_name == "d1.cloudfront.net"
    error_message = "the distribution must accept the domain"
  }
}
