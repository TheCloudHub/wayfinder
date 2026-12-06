variable "aws_region" {
  type        = string
  description = "AWS region for all resources."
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

variable "repository" {
  type        = string
  description = "Source repository, recorded in the default tags."
  default     = "TheCloudHub/wayfinder"
}

variable "name" {
  type        = string
  description = "Base name for the Wayfinder resources."
  default     = "wayfinder"
}

variable "function_name" {
  type        = string
  description = "Lambda function name. Empty = var.name. Changing it replaces the function, so its Function URL changes too (used once to rotate a leaked URL)."
  default     = ""

  # The deploy/plan roles and the permissions boundary are scoped to
  # "<name>*", so the function must stay under that prefix.
  validation {
    condition     = var.function_name == "" || startswith(var.function_name, var.name)
    error_message = "function_name must start with var.name (IAM policies are scoped to that prefix)."
  }
}

variable "image_uri" {
  type        = string
  description = "ECR image URI (with tag or digest) for the Lambda container. Leave blank on first apply to create the ECR repo only."
  default     = ""
}

variable "bedrock_llm_model_id" {
  type        = string
  description = "Bedrock generation model id (inference profile)."
  default     = "us.amazon.nova-2-lite-v1:0"
}

variable "bedrock_embed_model_id" {
  type        = string
  description = "Bedrock embeddings model id."
  default     = "amazon.titan-embed-text-v2:0"
}

variable "s3_vector_bucket" {
  type        = string
  description = "Amazon S3 Vectors bucket name."
  default     = "wayfinder-rag"
}

variable "s3_vector_index" {
  type        = string
  description = "Amazon S3 Vectors index name."
  default     = "knowledge-base"
}

variable "memory_size" {
  type        = number
  description = "Lambda memory (MB). vCPU scales with memory."
  default     = 1024
}

variable "timeout" {
  type        = number
  description = "Lambda timeout in seconds."
  default     = 60
}

variable "provisioned_concurrency" {
  type        = number
  description = "Warm instances kept initialized on the live alias. 0 disables (cheapest); set >0 to remove cold starts."
  default     = 0
}

variable "function_url_auth_type" {
  type        = string
  description = "Auth for the Function URL. AWS_IAM requires SigV4 signed requests; NONE makes the endpoint PUBLIC."
  default     = "AWS_IAM"

  validation {
    condition     = contains(["AWS_IAM", "NONE"], var.function_url_auth_type)
    error_message = "function_url_auth_type must be 'AWS_IAM' or 'NONE'."
  }
}

variable "function_url_cors_allow_origins" {
  type        = list(string)
  description = "Exact origins (scheme://host[:port]) allowed to call the Function URL from a browser. Empty = no CORS (same-origin only). Wildcards are rejected."
  default     = []

  validation {
    condition = alltrue([
      for o in var.function_url_cors_allow_origins : can(regex("^https?://[^*/\\s]+$", o))
    ])
    error_message = "Each origin must be an exact scheme://host[:port] with no path or '*' wildcard."
  }
}

variable "vpc_subnet_ids" {
  type        = list(string)
  description = "Private subnet ids (with NAT or VPC endpoints) to run the Lambda in. Empty = no VPC (default)."
  default     = []
}

variable "vpc_id" {
  type        = string
  description = "VPC id for the Lambda security group. Required when vpc_subnet_ids is set."
  default     = ""

  validation {
    condition     = length(var.vpc_subnet_ids) == 0 || var.vpc_id != ""
    error_message = "vpc_id must be set when vpc_subnet_ids is non-empty."
  }
}

variable "egress_allowed_cidrs" {
  type        = list(string)
  description = "IPv4 CIDRs the Lambda may reach on 443 (and 80 if allowed) when in a VPC."
  default     = ["0.0.0.0/0"]
}

variable "allow_http_egress" {
  type        = bool
  description = "Also allow plain-HTTP (port 80) egress when in a VPC, for http:// docs URLs."
  default     = false
}

variable "log_retention_days" {
  type        = number
  description = "CloudWatch log retention in days."
  default     = 14
}

# ── MCP data sources ─────────────────────────────────────────────────────────
variable "mcp_servers_json" {
  type        = string
  description = "MCP server config JSON (see mcp_servers.example.json). Empty disables MCP. Reference secrets as $${ssm:/wayfinder/mcp/...}; never inline them."
  default     = ""

  validation {
    condition     = trimspace(var.mcp_servers_json) == "" || can(jsondecode(var.mcp_servers_json).servers)
    error_message = "mcp_servers_json must be empty or JSON with a top-level \"servers\" list."
  }

  # Shift-left secret guard: Lambda env vars are readable via the API and land
  # in Terraform state, so header values must be references, not tokens.
  validation {
    condition = trimspace(var.mcp_servers_json) == "" || alltrue(flatten([
      for s in try(jsondecode(var.mcp_servers_json).servers, []) : [
        for v in values(try(s.headers, {})) : can(regex("^[^$]*\\$\\{[^}]+\\}[^$]*$", v))
      ]
    ]))
    error_message = "Every MCP header value must contain a $${ssm:...} or $${ENV} reference; inline secrets are not allowed."
  }
}

variable "mcp_ssm_prefix" {
  type        = string
  description = "SSM path prefix the Lambda may read MCP secrets from (least privilege)."
  default     = "/wayfinder/mcp/"

  validation {
    condition     = can(regex("^/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*/$", var.mcp_ssm_prefix))
    error_message = "mcp_ssm_prefix must be an absolute SSM path ending in /, e.g. /wayfinder/mcp/."
  }
}

variable "mcp_ssm_kms_key_arn" {
  type        = string
  description = "Customer-managed KMS key ARN for the MCP SecureStrings. Empty = AWS-managed aws/ssm key."
  default     = ""
}

variable "mcp_ingest_api_enabled" {
  type        = bool
  description = "Expose POST /api/ingest/mcp. Requires function_url_auth_type = AWS_IAM."
  default     = false

  validation {
    condition     = !var.mcp_ingest_api_enabled || var.function_url_auth_type == "AWS_IAM"
    error_message = "mcp_ingest_api_enabled requires function_url_auth_type = \"AWS_IAM\" (never expose ingestion publicly)."
  }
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
