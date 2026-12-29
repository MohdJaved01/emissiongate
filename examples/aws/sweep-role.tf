# A role for the first job of examples/workflows/emissiongate-sweep.yml. It reads your state and
# CloudWatch, and can change nothing. Check it in your account with IAM Access Analyzer before you use it.
# EmissionGate itself never gets this role: only the steps that plan and that ask CloudWatch do.

variable "subject" {
  type        = string
  description = <<-EOT
    The `sub` claim of GitHub's token, in full. It names the repository and the branch, not the workflow: any
    workflow on that branch that may ask for a token can use this role, and read the state.
    For a repository that has the old form:
    `repo:OWNER/REPO:ref:refs/heads/main`. Repositories made after 15 July 2026 have the ids in it too:
    `repo:OWNER@OWNER_ID/REPO@REPO_ID:ref:refs/heads/main`.
  EOT

  validation {
    condition     = !strcontains(var.subject, "*") && endswith(var.subject, ":ref:refs/heads/main")
    error_message = "Name one repository and its default branch, without a wildcard."
  }
}

variable "state_bucket" {
  type        = string
  description = "The bucket with the state."
}

variable "state_key" {
  type        = string
  description = "The state file in it, in full."
}

variable "state_kms_key_arn" {
  type        = string
  default     = null
  description = "The KMS key of the bucket, if it has one of yours."
}

data "aws_partition" "current" {}

# There is one for each account. If yours has it, this finds it; if not, create it first.
data "aws_iam_openid_connect_provider" "github" {
  url = "https://token.actions.githubusercontent.com"
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [var.subject]
    }
  }
}

data "aws_iam_policy_document" "read" {
  statement {
    sid       = "State"
    actions   = ["s3:GetObject"]
    resources = ["arn:${data.aws_partition.current.partition}:s3:::${var.state_bucket}/${var.state_key}"]
  }

  statement {
    sid       = "StateBucket"
    actions   = ["s3:ListBucket"]
    resources = ["arn:${data.aws_partition.current.partition}:s3:::${var.state_bucket}"]

    condition {
      test     = "StringEquals"
      variable = "s3:prefix"
      values   = [var.state_key, "env:/"] # OpenTofu asks which workspaces there are
    }
  }

  # AWS does not let this action be limited to some resources.
  statement {
    sid       = "Loads"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"]
  }

  dynamic "statement" {
    for_each = var.state_kms_key_arn == null ? [] : [var.state_kms_key_arn]

    content {
      sid       = "StateKey"
      actions   = ["kms:Decrypt"]
      resources = [statement.value]
    }
  }

  # A plan with `-refresh=false` reads no resource. Your data sources are still read: add only the
  # `Describe`, `Get` or `List` actions that they need.
}

resource "aws_iam_role" "sweep" {
  name                 = "emissiongate-sweep"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "read" {
  name   = "read"
  role   = aws_iam_role.sweep.id
  policy = data.aws_iam_policy_document.read.json
}

output "role_arn" {
  value       = aws_iam_role.sweep.arn
  description = "For the repository's variable EMISSIONGATE_SWEEP_ROLE."
}
