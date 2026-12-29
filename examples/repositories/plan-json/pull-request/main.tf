# A made-up web service, from a module of the public registry. Nothing here is ever applied.
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.56"
    }
  }
}

# Dummy keys, so that this example plans without an AWS account. Yours has a real provider block, and a
# role that the workflow gets.
provider "aws" {
  region                      = "eu-west-1"
  access_key                  = "example"
  secret_key                  = "example"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
}

module "web" {
  source  = "terraform-aws-modules/autoscaling/aws"
  version = "9.3.2"

  name               = "web"
  availability_zones = ["eu-west-1a", "eu-west-1b"]
  image_id           = "ami-0syntheticarm"
  instance_type      = "m7g.large"
  min_size           = 2
  max_size           = 2
  desired_capacity   = 2

  tags = {
    Environment = "dev"
    Owner       = "web"
  }
}
