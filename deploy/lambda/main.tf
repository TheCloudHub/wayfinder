data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region # `.name` is deprecated in AWS provider v6

  s3vectors_bucket_arn = "arn:aws:s3vectors:${local.region}:${local.account_id}:bucket/${var.s3_vector_bucket}"

  function_name = var.function_name != "" ? var.function_name : var.name

  # Opt-in: run the Lambda inside a VPC so its egress is network-controlled.
  use_vpc = length(var.vpc_subnet_ids) > 0

  # MCP data sources: off unless a server config is supplied. stdio servers
  # stay disabled in Lambda (MCP_ALLOW_STDIO is never set here).
  mcp_enabled = trimspace(var.mcp_servers_json) != ""
  mcp_env = local.mcp_enabled ? {
    MCP_SERVERS_JSON       = var.mcp_servers_json
    MCP_SSM_PREFIX         = var.mcp_ssm_prefix
    MCP_INGEST_API_ENABLED = tostring(var.mcp_ingest_api_enabled)
  } : {}
}

# ── Container registry ───────────────────────────────────────────────────────
resource "aws_ecr_repository" "this" {
  #checkov:skip=CKV_AWS_136:AES256 (ECR default) by decision: no customer-managed KMS key.
  name = var.name
  # A tag (the git SHA) always means the same image; redeploys reuse it.
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

}

# Allow the Lambda service to pull images from this repo (required for
# container-image functions).
resource "aws_ecr_repository_policy" "lambda_pull" {
  repository = aws_ecr_repository.this.name
  policy = jsonencode({
    Version = "2008-10-17"
    Statement = [{
      Sid       = "LambdaECRImageRetrievalPolicy"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
      Condition = {
        StringLike = {
          "aws:sourceArn" = "arn:aws:lambda:${local.region}:${local.account_id}:function:${var.name}*"
        }
      }
    }]
  })
}

# ── IAM role for the Lambda ──────────────────────────────────────────────────
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${var.name}-lambda"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  # Created by deploy/bootstrap. The deploy role can only write this role's
  # policies while the boundary is attached, so it caps what the app can do.
  permissions_boundary = "arn:aws:iam::${local.account_id}:policy/${var.name}-lambda-boundary"
}

resource "aws_iam_role_policy_attachment" "basic" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "app" {
  # Bedrock: only Amazon foundation models + this account's inference profiles.
  statement {
    sid     = "BedrockInvoke"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:aws:bedrock:*::foundation-model/amazon.*",
      "arn:aws:bedrock:*:${local.account_id}:inference-profile/*",
    ]
  }

  # S3 Vectors: scoped to this project's bucket and its indexes.
  statement {
    sid = "S3Vectors"
    actions = [
      "s3vectors:CreateVectorBucket",
      "s3vectors:GetVectorBucket",
      "s3vectors:CreateIndex",
      "s3vectors:GetIndex",
      "s3vectors:ListIndexes",
      "s3vectors:PutVectors",
      "s3vectors:QueryVectors",
      "s3vectors:GetVectors",
      # Re-ingest removes stale chunks of a shrunk document.
      "s3vectors:ListVectors",
      "s3vectors:DeleteVectors",
    ]
    resources = [
      local.s3vectors_bucket_arn,
      "${local.s3vectors_bucket_arn}/index/*",
    ]
  }
}

# MCP secrets: read-only, SecureStrings under the MCP prefix only.
data "aws_iam_policy_document" "mcp_secrets" {
  count = local.mcp_enabled ? 1 : 0

  statement {
    sid       = "McpSecretsRead"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:${local.region}:${local.account_id}:parameter${var.mcp_ssm_prefix}*"]
  }

  # Only for a customer-managed key; the AWS-managed aws/ssm key needs no grant.
  dynamic "statement" {
    for_each = var.mcp_ssm_kms_key_arn == "" ? [] : [1]
    content {
      sid       = "McpSecretsDecrypt"
      actions   = ["kms:Decrypt"]
      resources = [var.mcp_ssm_kms_key_arn]
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["ssm.${local.region}.amazonaws.com"]
      }
    }
  }
}

resource "aws_iam_role_policy" "mcp_secrets" {
  count  = local.mcp_enabled ? 1 : 0
  name   = "${var.name}-mcp-secrets"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.mcp_secrets[0].json
}

resource "aws_iam_role_policy" "app" {
  name   = "${var.name}-app"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.app.json
}

# ── Optional VPC egress restriction ──────────────────────────────────────────
# Defence in depth for URL ingestion (SSRF): the app already blocks non-public
# targets, and in a VPC the security group additionally limits egress to the
# web ports and CIDRs you allow. Subnets must be PRIVATE with a NAT gateway (or
# VPC endpoints for Bedrock / S3 Vectors) so the function can reach AWS APIs.
resource "aws_security_group" "lambda" {
  count       = local.use_vpc ? 1 : 0
  name        = "${var.name}-lambda"
  description = "Wayfinder Lambda: no ingress; egress limited to HTTP(S)."
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "https" {
  for_each          = local.use_vpc ? toset(var.egress_allowed_cidrs) : toset([])
  security_group_id = aws_security_group.lambda[0].id
  description       = "HTTPS (AWS APIs via NAT/endpoints, docs ingestion)"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = each.value
}

resource "aws_vpc_security_group_egress_rule" "http" {
  for_each          = local.use_vpc && var.allow_http_egress ? toset(var.egress_allowed_cidrs) : toset([])
  security_group_id = aws_security_group.lambda[0].id
  description       = "Plain HTTP docs ingestion (disable with allow_http_egress=false)"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = each.value
}

resource "aws_iam_role_policy_attachment" "vpc" {
  count      = local.use_vpc ? 1 : 0
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

# ── Logs ─────────────────────────────────────────────────────────────────────
resource "aws_cloudwatch_log_group" "this" {
  #checkov:skip=CKV_AWS_158:Service-encrypted by default; no customer-managed KMS key by decision.
  #checkov:skip=CKV_AWS_338:Request logs are operational, not audit records; retention is var.log_retention_days (14 by default) to keep cost low.
  name              = "/aws/lambda/${local.function_name}"
  retention_in_days = var.log_retention_days
}

# ── Lambda (container image) ─────────────────────────────────────────────────
resource "aws_lambda_function" "this" {
  #checkov:skip=CKV_AWS_50:X-Ray tracing not needed for a low-traffic internal tool; enable it if latency debugging requires it.
  #checkov:skip=CKV_AWS_116:Invoked synchronously via the Function URL; a DLQ only applies to async invocations.
  #checkov:skip=CKV_AWS_173:Env vars hold config and SSM references only (validated in variables.tf); service-encrypted at rest.
  #checkov:skip=CKV_AWS_272:Code signing is not supported for container-image functions; images come from this account's ECR, pushed only by the reviewed deploy job.
  #checkov:skip=CKV_AWS_115:Reserved concurrency would take capacity from the account's small unreserved pool; the Function URL requires SigV4, so it cannot be flooded anonymously.
  count = var.image_uri == "" ? 0 : 1

  function_name = local.function_name
  role          = aws_iam_role.lambda.arn
  package_type  = "Image"
  image_uri     = var.image_uri
  memory_size   = var.memory_size
  timeout       = var.timeout
  publish       = true

  dynamic "vpc_config" {
    for_each = local.use_vpc ? [1] : []
    content {
      subnet_ids         = var.vpc_subnet_ids
      security_group_ids = [aws_security_group.lambda[0].id]
    }
  }

  environment {
    variables = merge({
      VECTOR_BACKEND         = "s3vectors"
      BEDROCK_LLM_MODEL_ID   = var.bedrock_llm_model_id
      BEDROCK_EMBED_MODEL_ID = var.bedrock_embed_model_id
      S3_VECTOR_BUCKET       = var.s3_vector_bucket
      S3_VECTOR_INDEX        = var.s3_vector_index
    }, local.mcp_env)
  }

  depends_on = [
    aws_cloudwatch_log_group.this,
    aws_ecr_repository_policy.lambda_pull,
    aws_iam_role_policy_attachment.vpc,
  ]
}

resource "aws_lambda_alias" "live" {
  count            = var.image_uri == "" ? 0 : 1
  name             = "live"
  function_name    = aws_lambda_function.this[0].function_name
  function_version = aws_lambda_function.this[0].version
}

resource "aws_lambda_provisioned_concurrency_config" "warm" {
  count                             = var.image_uri != "" && var.provisioned_concurrency > 0 ? 1 : 0
  function_name                     = aws_lambda_function.this[0].function_name
  qualifier                         = aws_lambda_alias.live[0].name
  provisioned_concurrent_executions = var.provisioned_concurrency
}

resource "aws_lambda_function_url" "this" {
  count              = var.image_uri == "" ? 0 : 1
  function_name      = aws_lambda_function.this[0].function_name
  qualifier          = aws_lambda_alias.live[0].name
  authorization_type = var.function_url_auth_type

  # CORS is configured on the Function URL only (AWS recommends this over
  # app-sent headers, which would be duplicated). No origins configured = no
  # CORS headers at all = browsers on other origins cannot read responses. The
  # bundled UI is same-origin and SigV4 callers (scripts/call_api.sh) need none.
  dynamic "cors" {
    for_each = length(var.function_url_cors_allow_origins) > 0 ? [1] : []
    content {
      allow_origins = var.function_url_cors_allow_origins
      allow_methods = ["GET", "POST"]
      allow_headers = [
        "content-type",
        "authorization",
        "x-amz-date",
        "x-amz-security-token",
        "x-amz-content-sha256",
      ]
      max_age = 3600
    }
  }
}
