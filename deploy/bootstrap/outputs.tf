output "deploy_role_arn" {
  description = "Apply role. Set repo variable AWS_DEPLOY_ROLE_ARN to this."
  value       = aws_iam_role.deploy.arn
}

output "plan_role_arn" {
  description = "Read-only plan role (drift check). Set repo variable AWS_PLAN_ROLE_ARN to this."
  value       = aws_iam_role.plan.arn
}

output "eval_role_arn" {
  description = "Bedrock-only role for the Eval workflow. Set repo variable AWS_EVAL_ROLE_ARN to this."
  value       = aws_iam_role.eval.arn
}

output "lambda_boundary_arn" {
  description = "Permissions boundary that deploy/lambda attaches to the Lambda role."
  value       = aws_iam_policy.lambda_boundary.arn
}

output "tf_state_bucket" {
  description = "Set repo variable TF_STATE_BUCKET to this."
  value       = aws_s3_bucket.state.id
}

output "state_alerts_topic_arn" {
  description = "SNS topic for state-tamper alerts. Subscribe via alert_email or the console."
  value       = aws_sns_topic.state_alerts.arn
}

output "oidc_provider_arn" {
  description = "GitHub Actions OIDC provider ARN."
  value       = aws_iam_openid_connect_provider.github.arn
}
