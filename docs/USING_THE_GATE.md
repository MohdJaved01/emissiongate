# Using the gate

For whoever looks after a repository with the gate in it. Not installed yet? Start with the [quickstart](QUICKSTART.md).

> **Before 1.0, do not make it a required check on real infrastructure.** [What is still missing](ENTERPRISE_READINESS.md#where-we-stand).

## What happens on a pull request

```mermaid
flowchart LR
  PR["pull request<br/>changes *.tf"] --> E["emissiongate-gate<br/>no token, no network"]
  E --> R["result, as an artefact"]
  R --> P["emissiongate-publish<br/>has a token,<br/>never sees the code"]
  P --> C["one comment<br/>and one check"]
  C --> H["a person merges,<br/>changes or accepts"]
```

1. **`emissiongate-gate` starts** when a pull request changes infrastructure code, gets a label or gets a review. A newer push cancels an older run.
2. **It reads the code before it plans it.** Code that could reach the network or read a secret is not planned, and the pull request is "not evaluated". [Which code that is](TROUBLESHOOTING.md#not-evaluated).
3. **It plans before and after**, in a container without network, or it reads [the plan your pipeline made](PLAN_JSON.md). It needs no AWS credentials: the gate puts dummy ones in place of yours.
4. **It computes** electricity and emissions for both, and tries lower-carbon ways to write the same resources. It keeps a suggestion only if a plan of it works.
5. **`emissiongate-publish` starts** when the first workflow has ended. It takes the result as untrusted data, decides the check again with the configuration of the default branch, and looks for an acceptance.
6. **It writes one comment**, and changes that same comment on later runs. It sets the check `EmissionGate / carbon`.
7. **It keeps the evidence** as an artefact of the workflow, for 90 days unless you [say otherwise](EVIDENCE.md).

It never pushes to a branch, approves or merges. No language model takes part.

See one: [pull request 1 of the demo estate](https://github.com/MohdJaved01/emissiongate-demo-estate/pull/1) adds two GPU servers. More in the [example repositories](EXAMPLES.md).

## How the check is decided

With the shipped thresholds, which [you can change](CONFIGURATION.md):

| Net change a year | Check | What a person does |
|---|---|---|
| less than 25 kgCO2e, or a decrease | passes | nothing |
| 25 to 100 kgCO2e | passes, with a warning | reads the comment |
| 100 kgCO2e or more | fails | takes a suggestion, or accepts it with a reason |
| not evaluated | fails | see [Troubleshooting](TROUBLESHOOTING.md#not-evaluated) |

## Turning a red check green

Change the code until it is below the threshold, or accept the increase:

1. **Label.** Somebody with write access adds `eg/carbon-accepted`.
2. **Review.** The same person submits a review, *Comment* or *Approve*, on the last commit. Its text is the reason, at least ten characters, for example "Two-week load test. It gets a schedule before production."
3. The gate runs again by itself. The check turns green, and the comment says who accepted and why.

It counts for exactly this commit. After a new push, somebody has to review again.

**It does not count** if a bot did it, if label and review are from two people, or if the author of the pull request accepts something in production or without a readable `Environment` tag. Your policy can ask for more, such as
[a team or a ticket](CONFIGURATION.md#who-may-accept). The comment says what is asked, and why an acceptance does not count.

## When it does not run

| What | Why |
|---|---|
| the pull request changes no infrastructure code | the `paths` of the first workflow |
| somebody writes a comment | only pushes, labels and reviews start it |
| the workflows are not on the default branch yet | GitHub starts the second one only from there |

**Pull requests from forks** work in the same way, because the first workflow needs no token. With plans of your own they are skipped: [an example for both](EXAMPLES.md).

## If you require the check

- Take `paths` out of `emissiongate-gate.yml`. Otherwise a pull request without infrastructure code waits for ever.
- Require `EmissionGate / carbon`, and not the job `evaluate`, which passes whatever the figure is.
- Leave `gate.not_evaluated_conclusion` at `failure`. GitHub counts a neutral check as passing.
- A pull request that changes `.github/` always fails, because it could have changed the gate. A maintainer merges it.
- **Protect `.github/**`** with a ruleset, for all branches. Whoever has write access can otherwise push a branch with a workflow that sets a green check of this name on somebody's commit. The other way is a GitHub App of your own that
  sets the check, required from that source ([threat model](THREAT_MODEL.md), B5.12).
- Turn on *Require branches to be up to date before merging*. A figure is for the default branch as it was when the check ran, and a merge by somebody else starts no new check.
- Somebody has to know the [runbooks](RUNBOOKS.md).

## Loads

A new resource is assumed to be half busy. For one that exists, you can give the gate the load that you measured, and the figure is then "observed", without that range.

Write one file for each resource, `metrics/<name>.json`, and give its parent directory as `telemetry` to `evaluate`. `<name>` is the name in the code with `-` for `_`: for `aws_autoscaling_group.web_app` it is `web-app.json`.

```json
{
  "synthetic": false,
  "start": "2026-11-20T00:00:00Z",
  "interval_hours": 1,
  "running": [4, 4, 3],
  "cpu": [0.42, 0.38, 0.55]
}
```

| Key | Meaning |
|---|---|
| `synthetic` | `false` for real measurements. It has to agree with `data-origin` |
| `start` | the first hour, with a time zone |
| `running` | how many instances ran in each hour |
| `cpu` | their average load in each hour, from 0 to 1. `null` if it is not known |
| `gpu` | the same for GPUs. Needed if the type has one |
| `requests` | optional: requests in each hour, to tell working hours from idle ones |
| `resource_id` | optional: `<name>` again. If it is another one, the file is not used |

- All lists have the same length, one value for each hour. The gate uses the last 35 days, and needs at least 500 hours.
- A file that does not fit, or ended more than 35 days ago, is not used. The comment says so, and the load is assumed. With fewer than 500 hours it is assumed too, without a note.
- **Only for resources in the root module**, and not with several projects. The name of a resource inside a module does not say which one it is.
- The directory must be outside the checkout. A pull request could otherwise bring its own loads.

Fetch the values in a job of its own, for example every night from CloudWatch, and keep them where the evaluate job can read them. We have no ready-made exporter yet; it is [planned](ENTERPRISE_READINESS.md).

## Prices

Without prices the cost is "unknown", and the carbon figure and the check are the same. With a `prices.json` in the `telemetry` directory the comment shows both. Make it on your own machine or in a monthly job. The command
uses no network and no AWS credentials.

- *From AWS's public prices.* Download the file of each region you use, for example
  `https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/eu-west-1/index.csv`. These are on-demand prices for
  Linux. Databases are not in this file, so their cost stays "unknown".

  ```bash
  emissiongate prices --price-list eu-west-1.csv --price-list eu-central-1.csv --out data/prices.json
  ```

- *From your bill.* Give it a Cost and Usage Report 2.0 export, as Parquet or CSV. These are your effective prices, after
  reservations and savings plans. Everyone who can read a pull request can work them out from the comments, so for a public
  repository use AWS's public prices.

  ```bash
  emissiongate prices --billing cur-export/ --out data/prices.json
  ```

## GitHub Enterprise

With data residency (`NAME.ghe.com`) nothing is different. On GitHub Enterprise Server the Action finds the server by itself, but **nobody has tested it on one yet**, and GitHub's current artefact actions do not run
there. So your workflow moves the result:

- after `evaluate`, and again after `publish`, upload the output `evidence-path` with
  `actions/upload-artifact` v3.2.2, the version GitHub names for servers, also when the step fails
  (`if: always()`);
- before `publish`, download the first one with `gh run download RUN_ID --dir evaluation`, where `RUN_ID` is
  `github.event.workflow_run.id` (version 3 of `actions/download-artifact` reads only its own run), and give
  that directory as `evaluation`;
- if the server's certificate is not from a public authority, give a PEM file as `ca-bundle`.

## Without the Action

If your organisation does not allow actions of others, take the workflows of the demo estate,
[`emissiongate-gate.yml`](../estate-repo/.github/workflows/emissiongate-gate.yml) and
[`emissiongate-publish.yml`](../estate-repo/.github/workflows/emissiongate-publish.yml). They install EmissionGate from a checkout and plan in a [sandbox](THREAT_MODEL.md) of the runner. Then

1. replace `ref: main` with the commit of a release;
2. replace the step that makes synthetic telemetry with [your loads](#loads), written to `$EG_DATA_DIR`, or take it out;
3. set `EG_DATA_ORIGIN: customer` in both.

## Limits

- **AWS only.** [What it reads and what gets a figure](COMPATIBILITY.md).
- **Figures are estimates** from published coefficients, not readings of a meter. [Methodology](METHODOLOGY.md).
- **Without loads, half busy is a guess.** That is why the figure has a range.
- It compares plans. It does not know what is really running, or what changes outside the code.
