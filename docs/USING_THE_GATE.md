# Using the PR gate — one pull request, step by step, and how another repo adopts it

> [!WARNING]
> **Demo, not for production use.** Do not make this gate a required check, or run it on a repository
> with real infrastructure, before 1.0. The hardening it needs is tracked in
> [ENTERPRISE_READINESS.md](ENTERPRISE_READINESS.md) (E1) and [THREAT_MODEL.md](THREAT_MODEL.md).

This page follows one real pull request from the moment it is opened to the carbon comment and check
on it, then explains what another repository needs to use the gate. It is the practical companion to
[GATE.md](GATE.md), the gate's specification. Figures come from
[emissiongate-demo-estate PR #1](https://github.com/MohdJaved01/emissiongate-demo-estate/pull/1) (run of
5 Oct 2026). All infrastructure, telemetry and prices are synthetic.

## Is EmissionGate a service any repo can use?

Almost. It is a **tool that runs in a repository's own CI**, like a linter. It is not a hosted service:
there is no EmissionGate server waiting for requests.

- A repository opts in by adding **one workflow file**. On every matching pull request, that
  repository's own GitHub Actions runner downloads EmissionGate, runs it, and is thrown away.
- Nothing runs in the `emissiongate` repository. Its code is only read.
- Today it handles Terraform or OpenTofu code for AWS, with limits that matter for real repositories:
  see [Adding the gate to another repository](#adding-the-gate-to-another-repository).

## Two repositories, two roles

| Repository | Role | Holds |
|---|---|---|
| [`MohdJaved01/emissiongate-demo-estate`](https://github.com/MohdJaved01/emissiongate-demo-estate) | the infrastructure repo (a fictional company's) | the `.tf` files, the workflow `.github/workflows/emissiongate-gate.yml` (the trigger), the PRs, the comment and the check |
| [`MohdJaved01/emissiongate`](https://github.com/MohdJaved01/emissiongate) (this one) | the engine | the `emissiongate gate` command, carbon factors, policy thresholds, fix templates |

The direction is **pull, not push**: the infrastructure repo's workflow fetches `emissiongate@main` each
time it runs. The workflow's source is [`estate-repo/.github/workflows/emissiongate-gate.yml`](../estate-repo/.github/workflows/emissiongate-gate.yml).

```mermaid
flowchart LR
  PR["PR changes *.tf"] --> WF["workflow in the<br/>infrastructure repo"]
  WF --> RUN["fresh Ubuntu runner"]
  EG["emissiongate repo<br/>(read only)"] -. checkout .-> RUN
  RUN --> PLAN["plan base and head<br/>offline, dummy credentials"]
  PLAN --> CALC["energy and kgCO2e<br/>before vs after"]
  CALC --> SUG["suggestions, each<br/>proven by tofu plan"]
  SUG --> OUT["one sticky comment<br/>+ pass / fail check"]
  OUT --> H["a human merges,<br/>fixes or acknowledges"]
```

## The run, start to finish

> **Since E1 (25 Oct 2026)** the reference workflow differs from the PR #1 run described below: the pull
> request is checked out into `estate/` and the engine into `engine/`; telemetry, outputs and the
> provider mirror sit outside `estate/`; the gate runs with `--ci --config-from-base`, so nothing in
> the pull request's tree can configure it; and an acknowledgement is a review on the head commit. See
> [estate-repo/.github/workflows/emissiongate-gate.yml](../estate-repo/.github/workflows/emissiongate-gate.yml)
> and [THREAT_MODEL.md](THREAT_MODEL.md).
>
> **Since 19 Nov 2026** the gate is two workflows. `emissiongate-gate.yml` evaluates with no token;
> [`emissiongate-publish.yml`](../estate-repo/.github/workflows/emissiongate-publish.yml) runs after it,
> never touches PR code, and posts the comment and the `EmissionGate / carbon` check (GATE.md §6).
> Steps 13–15 below now happen in that second workflow.

The whole job on PR #1 took about 69 seconds; the carbon check itself took 25.8 seconds.

### Trigger — on GitHub

1. **A developer opens or updates a pull request that changes a `.tf` file.** On PR #1 a developer adds
   an Auto Scaling group of two GPU servers (`g5.2xlarge`) in `gpu_fleet.tf`.
2. **GitHub matches the event to the workflow.** It runs for pull requests, only when a `.tf` file
   changed:

   ```yaml
   on:
     pull_request:
       types: [opened, synchronize, reopened, labeled, unlabeled]
       paths: ["**/*.tf"]
     pull_request_review:
       types: [submitted, dismissed]
   ```

   `synchronize` means new commits were pushed; `labeled`, `unlabeled` and the review events catch
   the acknowledgement. One run per PR is kept: a newer event cancels an older run that is still going.
3. **GitHub starts a fresh Ubuntu runner** (free for public repositories) with a short-lived
   `GITHUB_TOKEN`. Its permissions are `contents: read`, `pull-requests: write` (the one comment) and
   `issues: read` (the label); reviews and the reviewer's permission are read with the same token. The job has no AWS credentials.

### Setup — on the runner

4. **Check out the infrastructure repo with its full history** (`fetch-depth: 0`), so both `main` (before)
   and the PR branch (after) are available. `persist-credentials: false` keeps the token out of
   `.git/config`, where untrusted PR code could find it.
5. **Check out EmissionGate** from the other repository into `.emissiongate`. It is public, so no key is
   needed. This is the only link between the two repositories.
6. **Install the tools.** Python 3.12 and OpenTofu; the vetted AWS provider is restored from the Actions
   cache (downloaded only on a cache miss); the engine's Python packages are installed at the
   exact versions and hashes in its `requirements/`, then the `emissiongate` command itself. Planning can use only that one provider, so PR code cannot pull in other plugins.
7. **Make the utilisation data.** The gate needs to know how busy existing servers are. In this demo the
   data is synthetic, generated with the same seed as the estate; no `.tf` files are written:
   `emissiongate estate --telemetry-only --seed 42 --out data`.

### The carbon check — `emissiongate gate`

```bash
emissiongate gate --estate-dir . --base <main commit> --head <PR commit> \
  --pr 1 --repo MohdJaved01/emissiongate-demo-estate --post
```

8. **Screen the PR's code before planning it.** Untrusted HCL is planned only if it cannot reach the
   network or read secrets at plan time: no data sources, no non-local modules, no custom provider
   endpoints, no remote backend, no provider other than AWS, no absolute-path file reads
   (`core/safety.py`). Anything else makes the PR "not evaluated" — never a plan.
9. **Plan both versions.** `tofu plan` on `main` and on the PR head, each turned into JSON. Planning only
   describes what would change; it never creates anything. Plans use `-refresh=false`, the providers
   from the local mirror, and no credentials: tofu's environment is stripped of `AWS_*` and token
   variables, and the estate's provider block uses dummy keys. If either plan fails, the comment says
   "not evaluated". The PR #1 run predates 19 Nov 2026, when "not evaluated" passed as neutral; it
   now fails unless the policy sets `gate.not_evaluated_conclusion: neutral` (ADR-0022).
10. **Find what changed.** Resources are paired by address and marked added, removed or changed. Only
    energy-relevant settings count: instance type, count and region of Auto Scaling groups (with their
    launch templates and schedules), EC2 instances, RDS instances and EBS volumes. Everything else is
    listed as not assessed; so is a tags-only change.
11. **Work out energy and carbon before and after** with the same engine as the sweep: Cloud Carbon
    Footprint watts per vCPU and GPU, memory, data-centre overhead (PUE), then the region's grid
    intensity. Existing resources use their observed utilisation. New resources have no history, so
    they are **assumed** to run at 50% (CCF's default; a burstable `t` type at its baseline, which can also lower the range), shown as a 10–90% range.
    *PR #1: 0 → +683.5 kgCO2e/yr (range 263.1–1,103.9, assumed), +1,872 kWh/yr.*
12. **Suggest lower-carbon alternatives and prove them.** The sweep's fix templates (schedule, rightsize,
    Graviton) are applied to the PR's own code. A suggestion is kept only if `tofu plan` passes on it and shows the
    change it claims; one
    that fails is dropped and logged. No LLM is involved.
    *PR #1: run the fleet 08:00–20:00 on weekdays with 2 servers, −439.4 kgCO2e/yr (range −709.7 to
    −169.1, assumed). The plan passed.*
13. **Apply the thresholds** ([CONFIGURATION.md](CONFIGURATION.md)) to the net change (table below).

### Outcome — back on the PR

14. **Post or update one comment.** The first run creates it; every later run edits the same comment, so
    the PR never fills up with repeats. It shows the net change, a row per resource, the suggestions with
    their diffs, anything it could not quantify, and the check's own footprint.
    *PR #1: "This check ran in 25.8 s; its own energy ≈ 0.383 Wh (estimated, CodeCarbon; hosted runners
    expose no hardware counters)."*
15. **Set the check.** The job's pass or fail is the check on the PR. Whether a red check blocks merging
    is the team's own branch-protection setting. The gate never pushes to the branch, approves or merges.
16. **Keep the evidence.** The run's ledger and prediction are uploaded as an Actions artefact named
    `emissiongate-gate-<PR number>`, kept for 90 days. Then the runner is deleted. How to check that record,
    and how to keep it longer: [EVIDENCE.md](EVIDENCE.md).

## How the check is decided

| Net change per year | Check | What the human does |
|---|---|---|
| a decrease, or under 25 kgCO2e | ✅ pass | nothing |
| 25 to 100 kgCO2e | ✅ pass with a warning | the reviewer reads the comment |
| 100 kgCO2e or more | ❌ acknowledgement required | commit a suggestion, or add `eg/carbon-accepted` and a review giving the reason — PR #1 was here, at +683.5, until a human accepted it with a reason |
| plan failed, or code screened out | ❌ not evaluated (neutral if the policy says so) | fix the plan, or make the code plannable |
| tags only | a comment stating coverage (nothing carbon-relevant) | nothing |

## Turning a red check green

1. **Label** — a person with write access adds `eg/carbon-accepted`.
2. **Review** — the same person submits a pull-request review (Comment or Approve) on the
   latest commit, with the reason as the review body, for example "Two-week staging test; we will
   schedule it before production." Submitting the review re-runs the workflow.
3. **Re-run** — the gate accepts only if the latest `eg/carbon-accepted` label was added by a human
   (not a bot) with write, maintain or admin permission, and that same person reviewed **exactly the
   head commit** with a reason. The binding is the
   commit SHA, so a new push always needs a new review, whatever the commit dates say.
   In production, and for a resource without a readable `Environment` tag, that person must not have opened the pull request. Your
   policy can ask for more: named people or teams, a ticket, a longer reason ([CONFIGURATION.md](CONFIGURATION.md#who-may-accept)). The
   comment says what is asked, and why an acceptance does not count.
4. **Record** — who accepted, why and for which head commit is written to the ledger and shown in the
   comment.

The hackathon build (5 Oct 2026, PR #1) used a label plus a comment, matched by time. E1 replaced it:
commit dates are set by the author, so a time comparison could carry an old acknowledgement over to a
new push (docs/THREAT_MODEL.md, B4).

## No LLM in the gate

The gate uses **no LLM**: the runner has neither Ollama nor the model, and every figure in the comment is
calculated. The local model (`gpt-oss:20b` via Ollama, on the laptop's CPU) is used only by the sweep in
local mode, to choose a fix's parameters from allowed options (`decide_patch`, medium reasoning), to
repair a failed plan, and to write the PR narrative (`narrative`, low reasoning). It never produces a
published number.

| Mode | LLM | Measured on seed 42 |
|---|---|---|
| `run --mode local` (sweep) | Ollama, `gpt-oss:20b` | 8 calls, 6,624 tokens, ≈ 5.2 Wh per run (estimated) |
| `run --mode offline` (sweep) | none: rules choose, templates write | ≈ 0.36 Wh per run (estimated) |
| `gate` on GitHub | none | 25.8 s, ≈ 0.38 Wh (estimated) |
| `run --mode live` | — | designed, not built: would open real PRs from the sweep |

## When the gate does not run

| Situation | Why |
|---|---|
| The PR changes no `.tf` file | the workflow's `paths` filter skips it |
| Someone only posts a comment | comments are not a trigger event |
| The repository has no workflow file | each repository opts in on its own |
| The PR comes from a fork | it runs the same way: the evaluate workflow needs no token, and the publish workflow posts the comment and check from the base repository (since 19 Nov 2026; before that, the comment appeared only in the job log) |

## Adding the gate to another repository

**Steps**

The [GitHub Action](../action.yml) does all of this (ADR-0030). Copy
[`emissiongate-gate.yml`](../examples/workflows/emissiongate-gate.yml) and
[`emissiongate-publish.yml`](../examples/workflows/emissiongate-publish.yml) from `examples/workflows/` to
`.github/workflows/` on the default branch, and make `EmissionGate / carbon` a required check. They are pinned
to a release by its full commit SHA, the same in both; the [release notes](https://github.com/MohdJaved01/emissiongate/releases)
give the SHA of a newer one, and Dependabot can update it. Then see steps 3 and 4 below for
utilisation data and thresholds.

**On GitHub Enterprise.** With data residency (`NAME.ghe.com`) nothing is different. On GitHub Enterprise
Server the Action finds the server by itself, but this is **not tested on one yet**, and GitHub's current
artefact actions do not run there. So the workflow moves the evaluation itself:

- after `evaluate`, and again after `publish`, upload the output `evidence-path` with
  `actions/upload-artifact` v3.2.2, the version GitHub names for servers, also when the step fails
  (`if: always()`);
- before `publish`, download the first one with `gh run download RUN_ID --dir evaluation`, where `RUN_ID` is
  `github.event.workflow_run.id` (version 3 of `actions/download-artifact` reads only its own run), and give
  that directory as `evaluation`;
- if the server's certificate is not from a public authority, give a PEM file as `ca-bundle`.

Without the Action, copy the workflows:

1. Copy both [`emissiongate-gate.yml`](../estate-repo/.github/workflows/emissiongate-gate.yml) and
   [`emissiongate-publish.yml`](../estate-repo/.github/workflows/emissiongate-publish.yml) from
   `estate-repo/.github/workflows/` into the repository's `.github/workflows/` on the default branch
   (a `workflow_run` workflow only runs from there). Nothing changes on the `emissiongate` side.
2. Pin the engine: replace `ref: main` with a commit SHA or tag, so a push to `emissiongate` cannot
   change the gate unannounced.
3. Replace the synthetic-telemetry step with real utilisation, written **outside the checkout** to
   `$EG_DATA_DIR/metrics/<resource-name>.json` (the Terraform name with `-` for `_`) in the format
   `emissiongate estate --telemetry-only` produces, but with `"synthetic": false`. Loads are from 0 to 1, one value an hour.
   The last 35 days count. A type with a GPU needs the `gpu` series.
   Without it, every changed resource is shown as an
   assumed range. Prices are optional too ([below](#prices)). Set `EG_DATA_ORIGIN: customer` in both workflows, so
   the comment does not call your figures synthetic.
4. To set thresholds, commit `.emissiongate/config.yml` to the default branch, or give every repository
   your organisation's file ([CONFIGURATION.md](CONFIGURATION.md)). With `--config-from-base` the gate
   reads the PR's base commit, so a PR cannot loosen its own check.
5. Optionally, require the `EmissionGate / carbon` check in branch protection, so an unacknowledged
   increase blocks merge. Do not require the `evaluate` job: it passes whatever the carbon result.
   Leave `gate.not_evaluated_conclusion: failure` as shipped: GitHub counts a neutral check as
   passing, so with `neutral` a PR that is not evaluated can merge.
   Pull requests that change `.github/` always fail the check (their evaluation ran the PR's own
   workflow); merge those separately.

<a id="prices"></a>**Prices.** The gate shows a cost if the telemetry directory has a `prices.json`. Make it on your own machine or
in a monthly job. The command uses no network and no AWS credentials.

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

**Works today**

- Terraform or OpenTofu for AWS: Auto Scaling groups with launch templates and schedules, EC2
  instances, RDS instances, EBS volumes. New resources are always handled, as an assumed range.
- Same-repository PRs on GitHub-hosted runners.

**Needs work before a real repository can rely on it**

- **Credentials.** Plans run with no credentials. The demo estate's provider block uses dummy keys and
  `skip_*` settings; a provider block that expects real credentials will not plan, so the PR is "not
  evaluated".
- **Real-world HCL.** If your own pipeline plans pull requests, the gate can read that plan instead
  ([PLAN_JSON.md](PLAN_JSON.md)), and this point and the two around it do not apply. The safety screen (step 8) refuses data sources, registry or git modules and remote
  backends. Most production repositories use at least one, so they would be "not evaluated" until the
  screen has a safe way to plan them.
- **Provider version.** Only the AWS provider `~> 6.0` from [`versions.tf`](../src/emissiongate/data/tofu/versions.tf) is
  mirrored; other pins fail to initialise.
- **Coverage.** [GATE.md](GATE.md) §3 lists the resource types that get a figure. Lambda, S3 and other types are
  listed as not assessed.
  Only AWS factors are vendored; Azure and Google Cloud need their own factor files.
- **Real utilisation data** (step 3) and a **pinned version** (step 2).
- **Cost figures** need a file with [prices](#prices). Without one the cost is "unknown", and the carbon figure and the
  check are the same.

What is built and what is designed only, across the whole project:
[README status table](../README.md#status-built-vs-designed).
