# The web service, for every environment.
variable "environment" {
  type = string
}

variable "servers" {
  type = number
}

variable "instance_type" {
  type    = string
  default = "m5.xlarge"
}

resource "aws_launch_template" "web" {
  name          = "web-${var.environment}"
  image_id      = "ami-0synthetic"
  instance_type = var.instance_type
}

resource "aws_autoscaling_group" "web" {
  name               = "web-${var.environment}"
  availability_zones = ["eu-west-1a", "eu-west-1b"]
  min_size           = var.servers
  max_size           = var.servers
  desired_capacity   = var.servers

  launch_template {
    id      = aws_launch_template.web.id
    version = aws_launch_template.web.latest_version
  }

  tag {
    key                 = "Environment"
    value               = var.environment
    propagate_at_launch = true
  }

  tag {
    key                 = "Owner"
    value               = "web"
    propagate_at_launch = true
  }
}
