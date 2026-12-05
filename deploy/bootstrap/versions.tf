terraform {
  required_version = ">= 1.6.0"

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
}
