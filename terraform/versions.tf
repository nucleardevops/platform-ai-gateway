terraform {
  required_version = ">= 1.9.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.80.0"
    }
  }

  # Backend settings (bucket, key, region, lock table) are passed by the
  # GitLab Terraform CI component per environment.
  backend "s3" {}
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "ai-gateway"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}
