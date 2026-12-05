terraform {
  # 1.11+: native S3 lockfiles (use_lockfile) are GA; also needed for
  # mock_provider in `terraform test`.
  required_version = ">= 1.11"

  # Remote state so CD runs share state. The Deploy workflow passes
  # bucket/key/region/kms_key_id and use_lockfile=true (native S3 locking).
  backend "s3" {}

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }
}

provider "aws" {
  region = var.aws_region

  # Refuse to run against any other account (wrong profile, wrong creds).
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = merge(var.tags, {
      managed-by = "terraform"
      repository = var.repository
      stack      = "lambda"
    })
  }
}
