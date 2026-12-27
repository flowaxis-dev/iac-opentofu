# A static site: a private bucket behind CloudFront, with one directory per version. deploy.yml uploads the files of the
# receipt, and the router function decides which version is live.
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
  description = "Name of the site, the same as static-site.name in pipeline.yaml. The bucket is <prefix>-<app>-site-<account>."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$", var.app))
    error_message = "Use at most 30 lowercase letters, digits and hyphens."
  }
}

variable "account_id" {
  type = string
}

variable "artifact" {
  description = "Receipt from the site-publish workflow."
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

variable "access_control_id" {
  description = "Origin access control of the prefix. The workflow gives it to the root as site_access_control."
  type        = string
}

variable "fallback" {
  description = "File for every address that is neither a page nor a file, such as the routes of a single-page application."
  type        = string
  default     = "index.html"
  validation {
    condition     = can(regex("^[A-Za-z0-9_-][A-Za-z0-9._/-]*[.]html$", var.fallback))
    error_message = "Name an HTML file of the build output, without a slash at the start."
  }
}

variable "pages" {
  description = "Prerendered addresses. /legal/terms serves legal/terms/index.html, and / serves index.html."
  type        = list(string)
  default     = []
  validation {
    condition     = alltrue([for page in var.pages : page == "/" || can(regex("^(/[A-Za-z0-9_~@-][A-Za-z0-9._~@-]*)+$", page))])
    error_message = "Each page starts with a slash and does not end with one."
  }
}

variable "content_security_policy" {
  type = string
  validation {
    condition     = length(trimspace(var.content_security_policy)) > 0
    error_message = "Set a policy, for example default-src 'self'."
  }
}

variable "headers" {
  description = "Other headers of the site, by lowercase name. They replace the defaults with the same name."
  type        = map(string)
  default     = {}
  validation {
    condition     = alltrue([for name in keys(var.headers) : can(regex("^[a-z][a-z0-9-]*$", name)) && !contains(["content-security-policy", "via", "warning"], name)])
    error_message = "Use lowercase names. The policy has its own variable, and CloudFront refuses via and warning."
  }
}

variable "api_routes" {
  description = "Paths that go to an API on the same origin, in order of precedence. origin_path is for a stage other than $default."
  type = list(object({
    path        = string
    domain_name = string
    origin_path = optional(string, "")
  }))
  default = []
  validation {
    condition     = alltrue([for route in var.api_routes : startswith(route.path, "/") && can(regex("^[a-z0-9.-]+$", route.domain_name))])
    error_message = "The path starts with a slash, and the domain name has no scheme and no path."
  }
}

variable "viewer_request_prelude" {
  description = "JavaScript that runs before the router and on every API route. It is the body of a function with the parameter event. Return an object with statusCode to answer, or nothing to go on."
  type        = string
  default     = null
  validation {
    condition     = var.viewer_request_prelude == null || try(length(trimspace(var.viewer_request_prelude)) > 0 && !can(regex("function\\s+handler\\b|\\bhandler\\s*=", var.viewer_request_prelude)), false)
    error_message = "Write the body of the function, without a function handler: the module has its own, and yours would never run."
  }
}

variable "redirects" {
  description = "Old address to new address, answered with 301. The old one is a path. The new one is a path or an https:// address."
  type        = map(string)
  default     = {}
  validation {
    condition     = alltrue([for old in keys(var.redirects) : old == "/" || can(regex("^(/[^/?#\\s]+)+$", old))])
    error_message = "Each old address starts with a slash, does not end with one, and has no query string."
  }
  validation {
    condition     = alltrue([for new in values(var.redirects) : new == "/" || can(regex("^(/|https://)[^/\\s][^\\s]*$", new))])
    error_message = "Each new address is a path that starts with one slash, or starts with https://."
  }
  validation {
    condition     = alltrue([for new in values(var.redirects) : !contains(keys(var.redirects), new == "/" ? new : trimsuffix(split("?", split("#", new)[0])[0], "/"))])
    error_message = "A new address must not be an old one too. Point each old address at the last one."
  }
}

variable "aliases" {
  description = "Own domain names. They need certificate_arn."
  type        = list(string)
  default     = []
}

variable "certificate_arn" {
  description = "Issued certificate in us-east-1, whatever the region of the application."
  type        = string
  default     = null
  validation {
    condition     = var.certificate_arn == null || can(regex("^arn:[a-z-]+:acm:us-east-1:", var.certificate_arn))
    error_message = "CloudFront only reads certificates in us-east-1."
  }
}

variable "price_class" {
  type    = string
  default = "PriceClass_All"
}

locals {
  name    = "${var.prefix}-${var.app}"
  release = replace(replace(trimsuffix(var.artifact.sha256_base64, "="), "+", "-"), "/", "_")
  apis    = { for route in var.api_routes : "${route.domain_name}${route.origin_path}" => route... }
  headers = merge({
    "referrer-policy"           = "strict-origin-when-cross-origin"
    "strict-transport-security" = "max-age=31536000"
    "x-content-type-options"    = "nosniff"
    "x-frame-options"           = "DENY"
  }, var.headers, { "content-security-policy" = var.content_security_policy })
  # Whether there is a prelude is no secret, even if its text is.
  guarded = nonsensitive(var.viewer_request_prelude != null)
  prelude = local.guarded ? templatefile("${path.module}/prelude.js.tftpl", { code = var.viewer_request_prelude }) : ""
  router = join("", [local.prelude, templatefile("${path.module}/router.js.tftpl", {
    handler = local.guarded ? "route" : "handler", release = local.release, pages = var.pages, fallback = var.fallback, redirects = var.redirects
  })])
  api_code      = join("", [local.prelude, file("${path.module}/api.js")])
  headers_code  = templatefile("${path.module}/headers.js.tftpl", { headers = local.headers })
  max_code      = 13652 # 10 KB in Base64, because length() counts characters and not bytes
  managed_cache = { optimized = "658327ea-f89d-4fab-a63d-7e88639e58f6", disabled = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad" }
}

# No versioning: a file never changes after its upload, and the ZIP stays in the versioned artifact bucket.
resource "aws_s3_bucket" "this" {
  bucket = "${local.name}-site-${var.account_id}"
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
        Resource  = [aws_s3_bucket.this.arn, "${aws_s3_bucket.this.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "OwnDistribution"
        Effect    = "Allow"
        Principal = { Service = "cloudfront.amazonaws.com" }
        Action    = "s3:GetObject"
        Resource  = "${aws_s3_bucket.this.arn}/*"
        Condition = { StringEquals = { "aws:SourceArn" = aws_cloudfront_distribution.this.arn } }
      },
    ]
  })
}

resource "aws_cloudfront_function" "router" {
  name    = "${local.name}-router"
  runtime = "cloudfront-js-2.0"
  comment = "Picks the live version"
  code    = local.router
  publish = true
  lifecycle {
    precondition {
      condition     = length(base64encode(local.router)) <= local.max_code
      error_message = "CloudFront accepts functions of up to 10 KB. Shorten the prelude, the redirects or the pages."
    }
  }
}

# Without this the API routes would be outside a protection in the prelude.
resource "aws_cloudfront_function" "api" {
  count   = local.guarded && length(var.api_routes) > 0 ? 1 : 0
  name    = "${local.name}-api"
  runtime = "cloudfront-js-2.0"
  comment = "Prelude of the API routes"
  code    = local.api_code
  publish = true
  lifecycle {
    # CloudFront does not delete a function in use: first the distribution lets go of it.
    create_before_destroy = true
    precondition {
      condition     = length(base64encode(local.api_code)) <= local.max_code
      error_message = "CloudFront accepts functions of up to 10 KB. Shorten the prelude."
    }
  }
}

resource "aws_cloudfront_function" "headers" {
  name    = "${local.name}-headers"
  runtime = "cloudfront-js-2.0"
  comment = "Security headers"
  code    = local.headers_code
  publish = true
  lifecycle {
    precondition {
      condition     = length(local.headers_code) <= 10240
      error_message = "CloudFront accepts functions of up to 10 KB. Shorten the headers."
    }
  }
}

resource "aws_cloudfront_distribution" "this" {
  comment         = local.name
  enabled         = true
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = var.price_class
  aliases         = var.aliases

  origin {
    origin_id                = "site"
    domain_name              = aws_s3_bucket.this.bucket_regional_domain_name
    origin_access_control_id = var.access_control_id
  }

  dynamic "origin" {
    for_each = local.apis
    content {
      origin_id   = origin.key
      domain_name = origin.value[0].domain_name
      origin_path = origin.value[0].origin_path
      custom_origin_config {
        http_port              = 80
        https_port             = 443
        origin_protocol_policy = "https-only"
        origin_ssl_protocols   = ["TLSv1.2"]
      }
    }
  }

  default_cache_behavior {
    target_origin_id       = "site"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    compress               = true
    cache_policy_id        = local.managed_cache.optimized
    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.router.arn
    }
    function_association {
      event_type   = "viewer-response"
      function_arn = aws_cloudfront_function.headers.arn
    }
  }

  # Nothing is cached, and the API gets every header, cookie and query string except Host.
  dynamic "ordered_cache_behavior" {
    for_each = var.api_routes
    content {
      path_pattern             = ordered_cache_behavior.value.path
      target_origin_id         = "${ordered_cache_behavior.value.domain_name}${ordered_cache_behavior.value.origin_path}"
      viewer_protocol_policy   = "https-only"
      allowed_methods          = ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"]
      cached_methods           = ["GET", "HEAD"]
      compress                 = true
      cache_policy_id          = local.managed_cache.disabled
      origin_request_policy_id = "b689b0a8-53d0-40ab-baf2-68738e2966ac" # AllViewerExceptHostHeader
      dynamic "function_association" {
        for_each = aws_cloudfront_function.api
        content {
          event_type   = "viewer-request"
          function_arn = function_association.value.arn
        }
      }
    }
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = var.certificate_arn == null
    acm_certificate_arn            = var.certificate_arn
    ssl_support_method             = var.certificate_arn == null ? null : "sni-only"
    minimum_protocol_version       = var.certificate_arn == null ? null : "TLSv1.2_2021"
  }

  lifecycle {
    precondition {
      condition     = length(var.aliases) == 0 || var.certificate_arn != null
      error_message = "Own domain names need certificate_arn."
    }
  }
}

# deploy.yml reads this from the plan and from the state: where the files go, and which version is live.
output "site" {
  value = {
    bucket   = aws_s3_bucket.this.bucket
    release  = local.release
    artifact = var.artifact
    files    = distinct(concat([var.fallback], [for page in var.pages : page == "/" ? "index.html" : "${trimprefix(page, "/")}/index.html"]))
  }
  # Without this, a failed switch would still record the new version as the live one.
  depends_on = [aws_cloudfront_function.router]
}

output "domain_name" {
  value = aws_cloudfront_distribution.this.domain_name
}

output "distribution_id" {
  value = aws_cloudfront_distribution.this.id
}
