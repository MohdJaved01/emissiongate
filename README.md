# EmissionGate

**See what an infrastructure change does to emissions, before you merge it.** EmissionGate reads the OpenTofu or Terraform code of a pull request, works out the electricity and the kgCO2e for a year, and says so in one comment and one
check. Above a threshold that you set, a person has to accept the increase with a reason.

It runs in your own CI. There is no server of ours, and we get no data from you.

> [!WARNING]
> **Before 1.0, do not make it a required check on real infrastructure.** Nobody outside the project has tested its security or reviewed its method yet. [What is still missing](docs/ENTERPRISE_READINESS.md#where-we-stand).

**See it:** [a pull request that adds two GPU servers](https://github.com/MohdJaved01/emissiongate-demo-estate/pull/1): +683.5 kgCO2e a year (263.1 to 1,103.9, because the load is assumed), on made-up infrastructure.

## Try it

In a git repository with `.tf` files, on a branch. You need Docker, and no AWS credentials:

```bash
docker run --rm --network none -v "$PWD:/src:ro" --workdir /src \
  ghcr.io/mohdjaved01/emissiongate:0.8.0 gate --local
```

It prints the comment that a pull request would get. The [quickstart](docs/QUICKSTART.md) goes on from there: two workflow files, and every pull request has it. Or copy one of the [example repositories](docs/EXAMPLES.md).

## What it does

- **Computes** the change per resource, from published coefficients: [Cloud Carbon Footprint](https://www.cloudcarbonfootprint.org/) and the yearly average of the region's grid. If the load of a server is not known, you get a range. No language model takes part.
- **Suggests** a lower-carbon way to write the same thing, and only if a plan of it works: a smaller size, an ARM type, hours off at night.
- **Asks** a person above your threshold. The acceptance counts for one commit.
- **Keeps the evidence**, so that anyone can check a result later, or make it again.
- **Says what it does not know.** Resources without a figure are listed, and a plan it cannot read is never a pass.

It cannot apply, merge, approve or push anything. The part that plans a pull request's code has no token and no network. If your own pipeline makes the plan, that job has [rules of its own](docs/PLAN_JSON.md#your-plan-job-must-be-safe-on-its-own).

## What it does not do

- **AWS only**, and only what has servers or disks behind it. Lambda, S3 and other services that are paid by use have no figure. [The list](docs/COMPATIBILITY.md).
- **Estimates, not meter readings.** Hardware production, network traffic and green electricity contracts are not in it. [What may be said with the figures](docs/compliance/CARBON_CLAIMS.md).
- **GitHub first.** [GitLab and Jenkins](docs/PIPELINES.md) are new and nobody has tried them on a real server yet. Azure DevOps and Bitbucket are not supported.

## Documentation

[**mohdjaved01.github.io/emissiongate**](https://mohdjaved01.github.io/emissiongate/), or [docs/](docs/README.md) here.

| You want to | Read |
|---|---|
| set it up | [Quickstart](docs/QUICKSTART.md) · [Using the gate](docs/USING_THE_GATE.md) · [Plans of your own pipeline](docs/PLAN_JSON.md) |
| change the thresholds | [Configuration](docs/CONFIGURATION.md) · [Policy cookbook](docs/POLICY_COOKBOOK.md) |
| understand or check a figure | [Concepts](docs/CONCEPTS.md) · [Methodology](docs/METHODOLOGY.md) · [Evidence](docs/EVIDENCE.md) |
| fix a problem | [Troubleshooting](docs/TROUBLESHOOTING.md) · [Runbooks](docs/RUNBOOKS.md) |
| have it reviewed | [Security, privacy, legal, procurement](docs/compliance/README.md) · [Threat model](docs/THREAT_MODEL.md) |
| try it in your organisation | [Pilot guide](docs/PILOT.md) |
| know what changed | [Changelog](CHANGELOG.md) |

**The sweep.** The same engine can look for waste in infrastructure that already runs, and draft the fix. It is a first version: it writes a report and drafts, and opens pull requests only if the repository allows it and a person approves. [The sweep](docs/SWEEP.md).

EmissionGate began in a hackathon in October 2026. [That material](docs/hackathon/README.md) is kept as it was.

## Contributing and help

[CONTRIBUTING.md](CONTRIBUTING.md) · [SUPPORT.md](SUPPORT.md) · [code of conduct](CODE_OF_CONDUCT.md) · [who decides](GOVERNANCE.md) ·
[report a vulnerability](SECURITY.md)

## Licence

[Apache-2.0](LICENSE), with [NOTICE](NOTICE). Third-party components: [THIRD_PARTY.md](THIRD_PARTY.md).
