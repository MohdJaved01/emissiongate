# Compatibility and upgrades

What EmissionGate runs with, and what to do when you change its version. For whoever plans to use it. "Tested" means that our CI runs it on every change. "Not tested" means that it should work, and nobody has tried.

## Where it runs

| | Supported | Tested |
|---|---|---|
| GitHub.com | yes | yes, and used in the [example repositories](EXAMPLES.md) |
| GitHub Enterprise Cloud, also with data residency | yes | not tested |
| GitHub Enterprise Server | yes, with [some steps of your own](USING_THE_GATE.md#github-enterprise) | not tested |
| GitLab, on gitlab.com or your own server | since 0.9.0: [one job](PIPELINES.md), with a plan that your pipeline makes | against made-up answers of its API, not on a server |
| Jenkins, with code on GitHub or GitLab | since 0.9.0: [a shared library](PIPELINES.md#jenkins), with a plan that your pipeline makes | its script, not in Jenkins |
| Azure DevOps, Bitbucket Cloud | since 0.9.0: [one job](PIPELINES.md#azure-devops), with a plan that your pipeline makes. Only people whom your policy names can accept | against made-up answers of their APIs, not on a server |
| Bitbucket Data Center | no | |
| Runners: Linux x86-64 and ARM64, with Docker | yes | yes |
| Runners: Windows, macOS | no, the Action needs Linux | |
| Your own machine: Linux | yes | yes |
| Your own machine: macOS, Windows | with Docker, or with Python and OpenTofu | not tested in CI; developed on Windows |
| Python, without the container | 3.12 and 3.13 | yes |
| git, without the container | 2.41 or later | the image's, and 2.54 |

Self-hosted runners need version 2.327.1 or later.

## What it reads

| | Supported | Tested |
|---|---|---|
| Code, planned by the gate | what OpenTofu 1.13 and version 6.75 of the AWS provider can plan offline | yes |
| Code with `required_providers` for AWS 5 or older | no. Use a plan | |
| Code with remote modules, data sources, a backend in the code, or other providers | no. Use a plan | |
| Plans of OpenTofu 1.8 or later | yes | with 1.13 |
| Plans of Terraform, from 1.8 | yes. The gate never runs Terraform | with 1.9.8 |
| Plans with AWS provider 5 or older | yes, but a region set by a variable is often not in them | in part |
| Terragrunt | give the plans it makes, one for each unit | not tested |
| CloudFormation, CDK, Pulumi, Helm | no | |

## What gets a figure

AWS only. Auto Scaling groups with their templates and schedules, EC2 instances, EKS node groups, ECS on Fargate, RDS, Aurora, DocumentDB, Neptune, ElastiCache, OpenSearch, Redshift, MSK, SageMaker endpoints and EBS volumes. The
exact list, with what is read of each: [gate specification](GATE.md#carbon-relevant-attributes).

Not measured, and listed as "not assessed": Lambda, S3 and serverless services, because their energy follows their use and a plan does not say it. Some instance types have no published power figures and are "not quantified".

## What stays the same between versions

Versions follow [semantic versioning](https://semver.org). These do not change without notice: commands and options, configuration files, exit codes, reason codes, the check's name `EmissionGate / carbon`, and the files of a run. A
removal comes after a minor version that warns. **Before 1.0 a minor version may break things**, and the [changelog](../CHANGELOG.md) says so ([ADR-0021](adr/0021-support-matrix-and-compatibility.md)).

Security fixes go into [these versions](../SECURITY.md#supported-versions).

## Upgrade

1. Read the changelog between your version and the new one.
2. In **one** pull request, change the commit and the version comment in both workflows. The SHA is in the [release](https://github.com/MohdJaved01/emissiongate/releases). Dependabot can propose it.
3. The check on that pull request fails with `workflow_untrusted`, because it changes `.github/`. That is on purpose. A maintainer reads it and merges.
4. Run `emissiongate config validate` with the new version on your file, or look at the next comment: it names keys that got a new name.
5. Open pull requests get the new version when they run again.

What else to do, by the version you come from. Do every row from yours down to the last one:

| From | To | Do |
|---|---|---|
| 0.2 | 0.3 | expect more acknowledgements: more kinds of resources have a figure |
| 0.3 | 0.4 | if you read the gate's JSON, `usd_synthetic_yr_delta` is now `usd_yr_delta` |
| 0.4 | 0.5 | give every suppression an `owner`, a `reason` and `until`. Take `gate.watch_paths` out of a copied `policy.yaml`. In production the author can no longer accept; if you work alone, [replace the rule](POLICY_COOKBOOK.md#i-work-alone) |
| 0.5 | 0.6 | give `calibrate` and `reconcile` a new directory for `--out`. Ledgers of 0.5 and before cannot be verified |
| 0.6 | 0.7 | expect exit code 2, no longer 0 or 1, when GitHub did not take a result. No change to files |
| 0.7.0 | 0.7.1 | keep `fetch-depth: 0` in the checkout step. If you make your own plans, take the check of the merge commit from [our workflow](../examples/workflows/emissiongate-gate.plan-json.yml), and with Atlantis set `--checkout-strategy=merge` |
| 0.7 | 0.8 | if the gate uses your metrics, expect a range where fewer than 500 hours have a known load. If you read the sweep's JSON, `usd_synthetic_saved_yr` is now `usd_saved_yr`. If you run the demo, run `emissiongate estate` again |
| 0.8 | 0.9 | if you copied a workflow of ours that runs `tofu plan`, add `> /dev/null` to that command: what it prints can have secrets, and many people can read the job's log. No change to files |
| 0.9 | 0.10 | expect wider ranges in four US regions; no figure changes. If you set `EG_FACTORS_DIR`, add `egrid_grid.json` to that folder. On GitLab, turn on [*Skip branch pipelines for merge requests*](PIPELINES.md#2-the-settings-of-the-project-with-the-infrastructure) |

Something went wrong? [Go back](RUNBOOKS.md#take-back-a-version).
