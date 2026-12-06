variable "aws_region" {
  type        = string
  description = "AWS region."
  default     = "us-east-1"
}

variable "aws_account_id" {
  type        = string
  description = "The only AWS account this stack may touch (provider allowed_account_ids)."

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account id."
  }
}

variable "name" {
  type        = string
  description = "Base name for resources."
  default     = "wayfinder"
}

variable "github_org" {
  type        = string
  description = "GitHub org that owns the repo."
  default     = "TheCloudHub"
}

variable "github_repo" {
  type        = string
  description = "GitHub repository name."
  default     = "wayfinder"
}

# Immutable OIDC subject prefix (repo:ORG@ORGID/REPO@REPOID). The repo enforces
# immutable subject claims, so the numeric IDs must be matched in the trust.
variable "oidc_sub_prefix" {
  type        = string
  description = "Immutable OIDC subject prefix for this repo."
  default     = "repo:TheCloudHub@82324272/wayfinder@1379486680"
}

variable "state_bucket_name" {
  type        = string
  description = "Globally-unique S3 bucket name for Terraform state."
}

variable "lambda_state_key" {
  type        = string
  description = "State key the Deploy workflow uses for deploy/lambda. The deploy role may access only this key (and its .tflock)."
  default     = "wayfinder/lambda.tfstate"

  validation {
    condition     = !startswith(var.lambda_state_key, "bootstrap/")
    error_message = "lambda_state_key must not be under bootstrap/, which holds the admin-only bootstrap state."
  }
}

variable "deploy_environment" {
  type        = string
  description = "GitHub environment whose jobs may assume the deploy (apply) role. Give it required reviewers."
  default     = "production"
}

variable "plan_role_ref" {
  type        = string
  description = "Git ref whose workflow runs may assume the read-only plan role (drift detection)."
  default     = "refs/heads/main"
}

variable "alert_email" {
  type        = string
  description = "Optional email subscribed to state-tamper alerts (confirm the subscription email). Empty = topic only."
  default     = ""
}

variable "audit_log_retention_days" {
  type        = number
  description = "Days to keep CloudTrail data-event logs for the state bucket."
  default     = 365
}

variable "mcp_ssm_prefix" {
  type        = string
  description = "SSM prefix the Lambda may read MCP secrets from; must match deploy/lambda's mcp_ssm_prefix (bounded in boundary.tf)."
  default     = "/wayfinder/mcp/"
}

variable "enable_account_baseline" {
  type        = bool
  description = "Create the account-wide baseline (management-events trail, IAM Access Analyzer). Turn off if another stack or AWS Organizations already provides it."
  default     = true
}

variable "enable_lambda_vpc" {
  type        = bool
  description = "Grant the deploy role the EC2 permissions needed to run the Lambda in a VPC."
  default     = false
}

variable "tags" {
  type        = map(string)
  description = "Tags applied to all resources."
  default = {
    service     = "wayfinder"
    owner       = "platform"
    cost-center = "engineering"
  }
}
