# ── Permissions boundary for the Lambda execution role ───────────────────────
# The deploy role writes the Lambda role's policies (deploy/lambda). Without a
# boundary it could grant that role anything and then run code with it, i.e.
# escalate to admin. The deploy role may create or change the Lambda role
# ONLY while this boundary is attached (see IamLambdaRole* in main.tf), and it
# cannot edit the boundary itself, so the Lambda role can never exceed this.
data "aws_iam_policy_document" "lambda_boundary" {
  #checkov:skip=CKV_AWS_111:This is a permissions boundary (a ceiling), not a grant; the role's own policies are resource-scoped.
  #checkov:skip=CKV_AWS_356:"*" only where AWS requires it (VPC ENI management) or is pinned by kms:ViaService to SSM; this is a ceiling, not a grant.
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:${var.aws_region}:${local.account_id}:log-group:/aws/lambda/${var.name}*"]
  }

  statement {
    sid     = "BedrockInvoke"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:aws:bedrock:*::foundation-model/amazon.*",
      "arn:aws:bedrock:*:${local.account_id}:inference-profile/*",
    ]
  }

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
      "s3vectors:ListVectors",
      "s3vectors:DeleteVectors",
    ]
    resources = [
      "arn:aws:s3vectors:${var.aws_region}:${local.account_id}:bucket/${var.name}-*",
      "arn:aws:s3vectors:${var.aws_region}:${local.account_id}:bucket/${var.name}-*/index/*",
    ]
  }

  statement {
    sid       = "McpSecretsRead"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:${var.aws_region}:${local.account_id}:parameter${var.mcp_ssm_prefix}*"]
  }

  statement {
    sid       = "McpSecretsDecrypt"
    actions   = ["kms:Decrypt"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.aws_region}.amazonaws.com"]
    }
  }

  # What AWSLambdaVPCAccessExecutionRole grants, for the optional VPC mode.
  statement {
    sid = "VpcNetworkInterfaces"
    actions = [
      "ec2:CreateNetworkInterface",
      "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeSubnets",
      "ec2:DeleteNetworkInterface",
      "ec2:AssignPrivateIpAddresses",
      "ec2:UnassignPrivateIpAddresses",
    ]
    resources = ["*"] # ENI actions are not resource-scopable at creation time
  }
}

resource "aws_iam_policy" "lambda_boundary" {
  name        = "${var.name}-lambda-boundary"
  description = "Ceiling for the ${var.name} Lambda execution role (stops deploy-role privilege escalation)."
  policy      = data.aws_iam_policy_document.lambda_boundary.json
}
