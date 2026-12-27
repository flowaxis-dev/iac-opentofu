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

run "without_a_prelude_the_api_has_no_function" {
  command = apply
  module {
    source = "../../../modules/static-site"
  }
  variables {
    prefix                  = "example"
    app                     = "example-web"
    account_id              = "111111111111"
    access_control_id       = "E2SYNTHETIC"
    content_security_policy = "default-src 'self'"
    api_routes              = [{ path = "/api/*", domain_name = "api.example.com" }]
  }
  assert {
    condition     = length(aws_cloudfront_function.api) == 0 && length(aws_cloudfront_distribution.this.ordered_cache_behavior[0].function_association) == 0
    error_message = "only a prelude needs a function on the API"
  }
  assert {
    condition     = strcontains(aws_cloudfront_function.router.code, "function handler(event)") && !strcontains(aws_cloudfront_function.router.code, "prelude")
    error_message = "the router must be the handler"
  }
}

run "a_prelude_guards_the_site_and_every_api_route" {
  command = apply
  module {
    source = "../../../modules/static-site"
  }
  variables {
    prefix                  = "example"
    app                     = "example-web"
    account_id              = "111111111111"
    access_control_id       = "E2SYNTHETIC"
    content_security_policy = "default-src 'self'"
    api_routes              = [{ path = "/api/*", domain_name = "api.example.com" }, { path = "/auth/*", domain_name = "auth.example.com" }]
    viewer_request_prelude  = "return { statusCode: 403 }; // synthetic"
    redirects               = { "/old" = "/new", "/" = "https://www.example.com/" }
  }
  assert {
    condition = alltrue([for behavior in aws_cloudfront_distribution.this.ordered_cache_behavior :
      [for item in behavior.function_association : [item.event_type, item.function_arn]] == [["viewer-request", aws_cloudfront_function.api[0].arn]]
    ])
    error_message = "an API route without the prelude is outside the protection"
  }
  assert {
    condition = alltrue([for code in [aws_cloudfront_function.router.code, aws_cloudfront_function.api[0].code] :
      length(split("return { statusCode: 403 }; // synthetic\n", code)) == 2 && length(split("function handler(event)", code)) == 2 && length(split("function route(event)", code)) == 2
    ])
    error_message = "both functions need the prelude, one handler and one route"
  }
  assert {
    condition     = strcontains(aws_cloudfront_function.router.code, "\"/old\":\"/new\"") && aws_cloudfront_function.api[0].name == "example-example-web-api"
    error_message = "the router needs the redirects, and the name comes from the prefix"
  }
}

run "the_limit_counts_the_bytes_of_the_sum" {
  command = plan
  module {
    source = "../../../modules/static-site"
  }
  variables {
    prefix                  = "example"
    app                     = "example-web"
    account_id              = "111111111111"
    access_control_id       = "E2SYNTHETIC"
    content_security_policy = "default-src 'self'"
    api_routes              = [{ path = "/api/*", domain_name = "api.example.com" }]
    # 6,000 characters and 12,000 bytes.
    viewer_request_prelude = "// ${join("", [for index in range(1000) : "éééééé"])}"
  }
  expect_failures = [aws_cloudfront_function.router, aws_cloudfront_function.api]
}

run "a_whole_handler_or_a_bad_redirect_is_refused" {
  command = plan
  module {
    source = "../../../modules/static-site"
  }
  variables {
    prefix                  = "example"
    app                     = "example-web"
    account_id              = "111111111111"
    access_control_id       = "E2SYNTHETIC"
    content_security_policy = "default-src 'self'"
    viewer_request_prelude  = "function handler(event) { return { statusCode: 403 }; }"
    redirects               = { "/a" = "/b", "/b" = "/c" }
  }
  expect_failures = [var.viewer_request_prelude, var.redirects]
}

run "the_example_opens_with_and_without_the_gate" {
  command = plan
  variables {
    access_token_sha256 = "3c469e9d6c5875d37a43f353d4f88e61fcf812c66eee3457465a40b0da4153e0"
  }
  assert {
    condition     = output.site.bucket == "example-example-web-site-111111111111"
    error_message = "the gate must not change the site"
  }
}
