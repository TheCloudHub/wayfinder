# Unit tests: no AWS calls (mocked provider). Run: terraform test
mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

# The state bucket is adopted with an import block; mocks cannot import.
override_resource {
  target = aws_s3_bucket.state
  values = {
    id  = "wayfinder-tfstate-111122223333"
    arn = "arn:aws:s3:::wayfinder-tfstate-111122223333"
  }
}

variables {
  aws_account_id    = "111122223333"
  state_bucket_name = "wayfinder-tfstate-111122223333"
}

run "apply_role_only_from_reviewed_environment" {
  command = plan

  assert {
    condition = anytrue([
      for c in data.aws_iam_policy_document.assume.statement[0].condition :
      c.test == "StringEquals" && c.variable == "token.actions.githubusercontent.com:sub" &&
      contains(c.values, "${var.oidc_sub_prefix}:environment:production")
    ])
    error_message = "The deploy role must trust only the production environment."
  }
}

run "plan_role_only_from_main" {
  command = plan

  assert {
    condition = anytrue([
      for c in data.aws_iam_policy_document.plan_assume.statement[0].condition :
      c.test == "StringEquals" && contains(c.values, "${var.oidc_sub_prefix}:ref:refs/heads/main")
    ])
    error_message = "The plan role must trust only the main branch."
  }
}

run "deploy_role_cannot_delete" {
  command = plan

  assert {
    condition = length([
      for a in flatten([for s in data.aws_iam_policy_document.deploy.statement : s.actions if try(s.effect, null) != "Deny"]) :
      a if can(regex("^(lambda|iam|logs|ecr|ec2):(Delete|Detach|Revoke)", a))
    ]) == 0
    error_message = "The deploy role must hold no Delete/Detach/Revoke actions on stack resources."
  }
}

run "state_bucket_tls_only_and_private" {
  command = plan

  assert {
    condition     = aws_s3_bucket_public_access_block.state.restrict_public_buckets && aws_s3_bucket_public_access_block.state.block_public_policy
    error_message = "The state bucket must block public access."
  }

  assert {
    condition     = data.aws_iam_policy_document.state_bucket.statement[0].effect == "Deny" && anytrue([for c in data.aws_iam_policy_document.state_bucket.statement[0].condition : c.variable == "aws:SecureTransport" && contains(c.values, "false")])
    error_message = "The state bucket policy must deny non-TLS requests."
  }
}

run "rejects_lambda_key_under_bootstrap" {
  command = plan

  variables {
    lambda_state_key = "bootstrap/lambda.tfstate"
  }

  expect_failures = [var.lambda_state_key]
}

run "lambda_role_writes_require_boundary" {
  command = plan

  assert {
    condition = alltrue([
      for st in data.aws_iam_policy_document.deploy.statement :
      anytrue([for c in st.condition : c.variable == "iam:PermissionsBoundary"])
      if length(setintersection(toset(st.actions), toset(["iam:CreateRole", "iam:PutRolePolicy", "iam:AttachRolePolicy", "iam:PutRolePermissionsBoundary"]))) > 0 && try(st.effect, null) != "Deny"
    ])
    error_message = "Every deploy-role statement that can write the Lambda role must require the permissions boundary."
  }

  assert {
    condition = anytrue([
      for st in data.aws_iam_policy_document.deploy.statement :
      try(st.effect, null) == "Deny" && contains(st.actions, "iam:DeleteRolePermissionsBoundary")
    ])
    error_message = "The deploy role must be explicitly denied removing the boundary."
  }
}

run "eval_role_is_bedrock_only" {
  command = plan

  assert {
    condition = alltrue([
      for a in flatten([for st in data.aws_iam_policy_document.eval.statement : st.actions]) :
      startswith(a, "bedrock:")
    ])
    error_message = "The eval role may only invoke Bedrock."
  }
}
