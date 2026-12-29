# A made-up web service. Nothing here is ever applied.
provider "aws" {
  region = "eu-west-1"
}

variable "ami_x86_64" {
  type    = string
  default = "ami-0synthetic"
}

variable "ami_arm64" {
  type    = string
  default = "ami-0syntheticarm"
}

resource "aws_launch_template" "web" {
  name          = "web"
  image_id      = var.ami_x86_64
  instance_type = "m5.large"
}

resource "aws_autoscaling_group" "web" {
  name               = "web"
  availability_zones = ["eu-west-1a", "eu-west-1b"]
  min_size           = 2
  max_size           = 2
  desired_capacity   = 2

  launch_template {
    id      = aws_launch_template.web.id
    version = aws_launch_template.web.latest_version
  }

  tag {
    key                 = "Environment"
    value               = "dev"
    propagate_at_launch = true
  }

  tag {
    key                 = "Owner"
    value               = "web"
    propagate_at_launch = true
  }
}
