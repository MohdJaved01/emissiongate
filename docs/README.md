# EmissionGate documentation

EmissionGate shows what an infrastructure change does to electricity use and emissions, in the pull request that makes the change. It reads OpenTofu and Terraform code for AWS, or a plan
that your own pipeline made, and posts one comment and one check. It runs in your CI. There is no server of ours, and we get no data from you.

> **Before 1.0, do not make it a required check on real infrastructure.** Nobody outside the project has tested its security or reviewed its method yet.
> [What is still missing](ENTERPRISE_READINESS.md#where-we-stand).

| You want to | Read |
|---|---|
| see it work, and add it to a repository | [Quickstart](QUICKSTART.md): under 10 minutes |
| understand the comment | [Concepts](CONCEPTS.md) |
| copy a repository that has it | [Example repositories](EXAMPLES.md) |
| know what it reads and what it cannot | [Compatibility](COMPATIBILITY.md) |
| find out why it says "not evaluated" | [Troubleshooting](TROUBLESHOOTING.md) |
| try it in your organisation | [Pilot guide](PILOT.md) |

**Set it up**

- [Using the gate](USING_THE_GATE.md): what happens on a pull request, loads and prices, GitHub Enterprise
- [Measured loads](METRICS.md): from CloudWatch, Prometheus or your own files
- [Configuration](CONFIGURATION.md), with the [reference of every key](CONFIG_REFERENCE.md) and a [policy cookbook](POLICY_COOKBOOK.md)
- [Plans your own pipeline makes](PLAN_JSON.md), with recipes for Atlantis, Terramate, HCP Terraform and others
- [GitLab, Jenkins, Azure DevOps and Bitbucket](PIPELINES.md): the gate as one job of a pipeline. Not tried on a real server yet
- [Before you push](LOCAL.md): on your own machine, or with pre-commit

**Run it**

- [Operations](OPERATIONS.md): reasons, exit codes, limits, logs, metrics
- [Runbooks](RUNBOOKS.md): when something is wrong
- [Evidence](EVIDENCE.md): check a result, make it again, keep it

**Check it**

- [Methodology](METHODOLOGY.md): every formula, factor and range
- [Gate specification](GATE.md) · [Threat model](THREAT_MODEL.md) · [Architecture](ARCHITECTURE.md) · [Decisions](adr/README.md)
- [Security, privacy, legal and procurement](compliance/README.md)

**Take part**

- [The sweep](SWEEP.md), the other mode, a first version
- [Contributing](../CONTRIBUTING.md) · [Developing](DEVELOPING.md) · [Changelog](../CHANGELOG.md) · [Get help](../SUPPORT.md) · [Report a vulnerability](../SECURITY.md)
