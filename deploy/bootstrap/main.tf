data "aws_caller_identity" "current" {}

locals {
  account_id      = data.aws_caller_identity.current.account_id
  state_bucket_a  = "arn:aws:s3:::${var.state_bucket_name}"
  lambda_role_arn = "arn:aws:iam::${local.account_id}:role/${var.name}-lambda"
}

# Bootstrap is applied by an ADMIN and owns everything the pipeline must not
# change itself: the OIDC provider, the apply (deploy) and plan roles, the
# state bucket and its KMS key (state.tf), and state auditing (audit.tf).

# ── GitHub OIDC provider ─────────────────────────────────────────────────────
resource "aws_iam_openid_connect_provider" "github" {
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1"]
}

# ── Apply role (deploy) ──────────────────────────────────────────────────────
# Only jobs running in the GitHub environment (which requires a reviewer's
# approval) can assume it: a branch push or pull request cannot.
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    effect  = "Allow"

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${var.oidc_sub_prefix}:environment:${var.deploy_environment}"]
    }
  }
}

resource "aws_iam_role" "deploy" {
  name               = "${var.name}-deploy"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "deploy" {
  # The bucket itself is managed here (state.tf); the pipeline only lists it.
  statement {
    sid       = "TerraformStateBucket"
    actions   = ["s3:ListBucket"]
    resources = [local.state_bucket_a]
  }

  # Only the Lambda stack's state and its native lockfile. Other keys in the
  # bucket (notably bootstrap/, this stack's own state) stay admin-only. The
  # state object is versioned and never deleted by Terraform.
  statement {
    sid       = "TerraformStateObject"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${local.state_bucket_a}/${var.lambda_state_key}"]
  }

  statement {
    sid       = "TerraformStateLock"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${local.state_bucket_a}/${var.lambda_state_key}.tflock"]
  }

  statement {
    sid       = "EcrAuth"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "EcrRepo"
    actions = [
      "ecr:CreateRepository",
      "ecr:DescribeRepositories",
      "ecr:DescribeImages",
      "ecr:ListTagsForResource",
      "ecr:TagResource",
      "ecr:PutImageScanningConfiguration",
      "ecr:PutImageTagMutability",
      "ecr:BatchCheckLayerAvailability",
      "ecr:GetDownloadUrlForLayer",
      "ecr:BatchGetImage",
      "ecr:InitiateLayerUpload",
      "ecr:UploadLayerPart",
      "ecr:CompleteLayerUpload",
      "ecr:PutImage",
      "ecr:SetRepositoryPolicy",
      "ecr:GetRepositoryPolicy",
    ]
    resources = ["arn:aws:ecr:${var.aws_region}:${local.account_id}:repository/${var.name}"]
  }

  # No Delete*/Detach*/Revoke* actions anywhere in this policy: the workflow
  # already refuses plans that delete, and IAM now enforces it too. Teardown
  # and replacements are admin-only.
  statement {
    sid = "Lambda"
    actions = [
      "lambda:CreateFunction",
      "lambda:UpdateFunctionCode",
      "lambda:UpdateFunctionConfiguration",
      "lambda:GetFunction",
      "lambda:GetFunctionConfiguration",
      "lambda:PublishVersion",
      "lambda:CreateAlias",
      "lambda:UpdateAlias",
      "lambda:GetAlias",
      "lambda:ListVersionsByFunction",
      "lambda:TagResource",
      "lambda:ListTags",
      "lambda:CreateFunctionUrlConfig",
      "lambda:UpdateFunctionUrlConfig",
      "lambda:GetFunctionUrlConfig",
      "lambda:PutProvisionedConcurrencyConfig",
      "lambda:GetProvisionedConcurrencyConfig",
    ]
    resources = ["arn:aws:lambda:${var.aws_region}:${local.account_id}:function:${var.name}*"]
  }

  statement {
    sid = "IamLambdaRoleRead"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:TagRole",
    ]
    resources = [local.lambda_role_arn]
  }

  # Create or change the Lambda role only while it carries the boundary
  # (boundary.tf), so its permissions can never exceed that ceiling.
  statement {
    sid = "IamLambdaRoleBounded"
    actions = [
      "iam:CreateRole",
      "iam:PutRolePolicy",
      "iam:PutRolePermissionsBoundary",
    ]
    resources = [local.lambda_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.lambda_boundary.arn]
    }
  }

  # Managed policies: only the two Lambda execution policies, and only with
  # the boundary in place.
  statement {
    sid       = "IamLambdaRoleAttach"
    actions   = ["iam:AttachRolePolicy"]
    resources = [local.lambda_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.lambda_boundary.arn]
    }
    condition {
      test     = "ArnEquals"
      variable = "iam:PolicyARN"
      values = [
        "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
      ]
    }
  }

  statement {
    sid       = "IamPassLambdaRoleToLambdaOnly"
    actions   = ["iam:PassRole"]
    resources = [local.lambda_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com"]
    }
  }

  # Belt and braces: never remove or rewrite the boundary.
  statement {
    sid    = "DenyBoundaryTampering"
    effect = "Deny"
    actions = [
      "iam:DeleteRolePermissionsBoundary",
      "iam:CreatePolicyVersion",
      "iam:DeletePolicy",
      "iam:DeletePolicyVersion",
      "iam:SetDefaultPolicyVersion",
    ]
    resources = [local.lambda_role_arn, aws_iam_policy.lambda_boundary.arn]
  }

  statement {
    sid       = "LogsDescribe"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"] # DescribeLogGroups does not support resource scoping
  }

  statement {
    sid = "Logs"
    actions = [
      "logs:CreateLogGroup",
      "logs:PutRetentionPolicy",
      "logs:TagResource",
      "logs:ListTagsForResource",
    ]
    resources = ["arn:aws:logs:${var.aws_region}:${local.account_id}:log-group:/aws/lambda/${var.name}*"]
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
    resources = ["arn:aws:s3vectors:${var.aws_region}:${local.account_id}:bucket/*"]
  }

  # Only when the Lambda runs in a VPC (deploy/lambda vpc_subnet_ids).
  dynamic "statement" {
    for_each = var.enable_lambda_vpc ? [1] : []
    content {
      sid = "Ec2Describe"
      actions = [
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeSecurityGroupRules",
        "ec2:DescribeSubnets",
        "ec2:DescribeVpcs",
        "ec2:DescribeNetworkInterfaces",
      ]
      resources = ["*"] # Describe* actions do not support resource scoping
    }
  }

  dynamic "statement" {
    for_each = var.enable_lambda_vpc ? [1] : []
    content {
      sid = "Ec2LambdaSecurityGroup"
      actions = [
        "ec2:CreateSecurityGroup",
        "ec2:AuthorizeSecurityGroupEgress",
        "ec2:CreateTags",
      ]
      resources = [
        "arn:aws:ec2:${var.aws_region}:${local.account_id}:security-group/*",
        "arn:aws:ec2:${var.aws_region}:${local.account_id}:security-group-rule/*",
        "arn:aws:ec2:${var.aws_region}:${local.account_id}:vpc/*",
      ]
    }
  }
}

resource "aws_iam_role_policy" "deploy" {
  name   = "${var.name}-deploy"
  role   = aws_iam_role.deploy.id
  policy = data.aws_iam_policy_document.deploy.json
}

# ── Plan role (read-only) ────────────────────────────────────────────────────
# Used by the scheduled drift check. It can refresh and plan deploy/lambda but
# cannot change any resource or the state object: it may only take and release
# the state lock.
data "aws_iam_policy_document" "plan_assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    effect  = "Allow"

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${var.oidc_sub_prefix}:ref:${var.plan_role_ref}"]
    }
  }
}

resource "aws_iam_role" "plan" {
  name                 = "${var.name}-plan"
  assume_role_policy   = data.aws_iam_policy_document.plan_assume.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "plan" {
  statement {
    sid       = "TerraformStateBucket"
    actions   = ["s3:ListBucket"]
    resources = [local.state_bucket_a]
  }

  statement {
    sid       = "TerraformStateRead"
    actions   = ["s3:GetObject"]
    resources = ["${local.state_bucket_a}/${var.lambda_state_key}"]
  }

  # A plan still takes the lock, so it needs to write and remove the lockfile.
  statement {
    sid       = "TerraformStateLock"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${local.state_bucket_a}/${var.lambda_state_key}.tflock"]
  }

  # Read-only counterparts of the deploy role's actions (what refresh calls).
  statement {
    sid = "ReadLambdaStack"
    actions = [
      "ecr:DescribeRepositories",
      "ecr:ListTagsForResource",
      "ecr:GetRepositoryPolicy",
      "lambda:GetFunction",
      "lambda:GetFunctionConfiguration",
      "lambda:ListVersionsByFunction",
      "lambda:GetAlias",
      "lambda:ListTags",
      "lambda:GetFunctionUrlConfig",
      "lambda:GetProvisionedConcurrencyConfig",
    ]
    resources = [
      "arn:aws:ecr:${var.aws_region}:${local.account_id}:repository/${var.name}",
      "arn:aws:lambda:${var.aws_region}:${local.account_id}:function:${var.name}*",
    ]
  }

  statement {
    sid = "ReadLambdaRole"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
    ]
    resources = ["arn:aws:iam::${local.account_id}:role/${var.name}-lambda"]
  }

  statement {
    sid       = "LogsDescribe"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"] # DescribeLogGroups does not support resource scoping
  }

  statement {
    sid       = "LogsTags"
    actions   = ["logs:ListTagsForResource"]
    resources = ["arn:aws:logs:${var.aws_region}:${local.account_id}:log-group:/aws/lambda/${var.name}*"]
  }

  dynamic "statement" {
    for_each = var.enable_lambda_vpc ? [1] : []
    content {
      sid = "Ec2Describe"
      actions = [
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeSecurityGroupRules",
        "ec2:DescribeSubnets",
        "ec2:DescribeVpcs",
      ]
      resources = ["*"] # Describe* actions do not support resource scoping
    }
  }
}

resource "aws_iam_role_policy" "plan" {
  name   = "${var.name}-plan"
  role   = aws_iam_role.plan.id
  policy = data.aws_iam_policy_document.plan.json
}

# ── Eval role (Bedrock only) ─────────────────────────────────────────────────
# The Eval workflow only calls Bedrock (local vector store), so it gets its
# own role instead of borrowing the deploy role's infrastructure permissions.
resource "aws_iam_role" "eval" {
  name                 = "${var.name}-eval"
  assume_role_policy   = data.aws_iam_policy_document.assume.json # production environment only
  max_session_duration = 3600
}

data "aws_iam_policy_document" "eval" {
  statement {
    sid     = "BedrockInvoke"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [
      "arn:aws:bedrock:*::foundation-model/amazon.*",
      "arn:aws:bedrock:*:${local.account_id}:inference-profile/*",
    ]
  }
}

resource "aws_iam_role_policy" "eval" {
  name   = "${var.name}-eval"
  role   = aws_iam_role.eval.id
  policy = data.aws_iam_policy_document.eval.json
}
