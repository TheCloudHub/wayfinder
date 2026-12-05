terraform {
  # 1.11+: native S3 lockfiles (use_lockfile) are GA; also needed for
  # mock_provider in `terraform test`.
  required_version = ">= 1.11"

  # Remote state, in its own key of the state bucket. The deploy role cannot
  # read or write this key (see TerraformStateObjects in main.tf), so the
  # pipeline cannot tamper with the state of its own permissions.
  #   terraform init -backend-config=backend.hcl   (copy backend.hcl.example)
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
      repository = "${var.github_org}/${var.github_repo}"
      stack      = "bootstrap"
    })
  }
}
