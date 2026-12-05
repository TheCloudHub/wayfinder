terraform {
  required_version = ">= 1.6.0"

  # Remote state so CD runs share state. The Deploy workflow passes
  # bucket/key/region and use_lockfile=true (native S3 locking, no DynamoDB).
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
}
