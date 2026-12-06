# Unit tests: no AWS calls (mocked provider). Run: terraform test
mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-east-1" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

variables {
  aws_account_id = "111122223333"
}

run "no_image_creates_infra_only" {
  command = plan

  assert {
    condition     = length(aws_lambda_function.this) == 0 && length(aws_lambda_function_url.this) == 0
    error_message = "With image_uri empty, no function or Function URL may be planned."
  }
}

run "image_deploys_iam_protected_url" {
  command = plan

  variables {
    image_uri = "111122223333.dkr.ecr.us-east-1.amazonaws.com/wayfinder:abc"
  }

  assert {
    condition     = aws_lambda_function_url.this[0].authorization_type == "AWS_IAM"
    error_message = "The Function URL must default to AWS_IAM auth."
  }

  assert {
    condition     = aws_lambda_alias.live[0].name == "live"
    error_message = "The Function URL must be served from the live alias."
  }
}

run "lambda_role_has_boundary" {
  command = plan

  assert {
    condition     = aws_iam_role.lambda.permissions_boundary == "arn:aws:iam::111122223333:policy/wayfinder-lambda-boundary"
    error_message = "The Lambda role must carry the bootstrap permissions boundary."
  }
}

run "mcp_off_by_default" {
  command = plan

  assert {
    condition     = length(aws_iam_role_policy.mcp_secrets) == 0
    error_message = "No SSM access unless MCP servers are configured."
  }
}

run "rejects_wrong_account_id" {
  command = plan

  variables {
    aws_account_id = "not-an-account"
  }

  expect_failures = [var.aws_account_id]
}

run "rejects_inline_mcp_secret" {
  command = plan

  variables {
    mcp_servers_json = "{\"servers\":[{\"name\":\"x\",\"transport\":\"http\",\"url\":\"https://example.com/mcp\",\"headers\":{\"Authorization\":\"Bearer abc123\"}}]}"
  }

  expect_failures = [var.mcp_servers_json]
}

run "rejects_public_mcp_ingest" {
  command = plan

  variables {
    function_url_auth_type = "NONE"
    mcp_ingest_api_enabled = true
  }

  expect_failures = [var.mcp_ingest_api_enabled]
}

run "function_name_override" {
  command = plan

  variables {
    image_uri     = "111122223333.dkr.ecr.us-east-1.amazonaws.com/wayfinder:abc"
    function_name = "wayfinder-api"
  }

  assert {
    condition     = aws_lambda_function.this[0].function_name == "wayfinder-api" && aws_cloudwatch_log_group.this.name == "/aws/lambda/wayfinder-api"
    error_message = "function_name must name both the function and its log group."
  }
}

run "rejects_function_name_outside_prefix" {
  command = plan

  variables {
    function_name = "other-app"
  }

  expect_failures = [var.function_name]
}

run "rejects_wildcard_cors" {
  command = plan

  variables {
    function_url_cors_allow_origins = ["*"]
  }

  expect_failures = [var.function_url_cors_allow_origins]
}
