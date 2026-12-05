variable "aws_region" {
  type        = string
  description = "AWS region."
  default     = "us-east-1"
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
