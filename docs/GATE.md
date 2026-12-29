# PR gate — carbon at merge time

The sweep (`emissiongate run`) finds waste in infrastructure that is **already running** and opens pull
requests to fix it. The gate (`emissiongate gate`) does the other half: it checks **every pull request
that changes infrastructure code**, before merge, and puts the carbon delta in front of the reviewer.

Same engine, two triggers. The gate reuses the factors, energy model, policy, patch templates, validator
and ledger. What is new is how it collects facts (from a plan diff, not from billing) and where it
reports (a PR comment and a check, not a new PR).

> This is the gate's specification. How the built gate behaves on a real PR, and what another
> repository needs: [USING_THE_GATE.md](USING_THE_GATE.md). Status of everything:
> [SWEEP.md](SWEEP.md#status-built-vs-designed).

## 1. How it behaves — one pull request, start to finish

1. An engineer opens or updates a PR on the infrastructure repo that touches `*.tf`.
2. Within about a minute the **`EmissionGate / carbon`** check is set and one comment is posted (updated in place on every
   push, never a new comment per push):
   - the net change in kWh/yr and kgCO2e/yr, and synthetic cost (or that it is unknown), for the PR as a whole
   - a row per changed resource: before, after, delta, and whether utilisation was **observed** (existing
     resource with telemetry) or **assumed** (new resource) — assumed figures are shown as a range
   - suggestions: lower-carbon alternatives from the same patch templates the sweep uses, each already
     validated with `tofu plan`, each with its own delta
   - anything it could not quantify, and why
3. The check result follows the gate's thresholds, which a repository or an organisation can set
   ([CONFIGURATION.md](CONFIGURATION.md)):

| Net change | Check | What the human does |
|---|---|---|
| decrease, or below `warn_kg_co2e_yr` | ✅ pass | nothing |
| between `warn` and `ack` thresholds | ✅ pass, with a warning in the comment | reviewer reads it |
| at or above `ack_kg_co2e_yr` | ❌ "carbon acknowledgement required" | apply a suggestion, **or** add the label `eg/carbon-accepted` **and** submit a pull-request review (Comment or Approve) on the latest commit giving the reason; the same person labels and reviews, and needs write access → the check re-runs and passes, recording who accepted and why. A new push needs a new review (E1). In production it must not be the author, and a policy can ask for more ([CONFIGURATION.md](CONFIGURATION.md#who-may-accept), ADR-0048) |
| of one environment or directory, at or above the threshold of its rule | the same, for that rule (ADR-0047) | the same |
| fewer resources with a figure than `gate.min_coverage` | ❌ "not evaluated", with the figures there are (ADR-0050) | make the rest plannable, or change the policy |
| plan failed or nothing quantifiable | ❌ "not evaluated" with the reason (`gate.not_evaluated_conclusion: failure`, the shipped default; `neutral` is allowed, but GitHub counts neutral as passing a required check — ADR-0022) | fix the plan, or make it plannable |

4. The gate never pushes to the branch, never merges, and never decides. Whether a failing check blocks
   merging is the team's branch-protection choice. Merge is still Gate 2 — a human.
5. Every gate run writes a prediction record for the PR's head commit and keeps it as a workflow
   artefact. After merge, `sync-feedback` fetches the record for the commit that was merged, and a later
   sweep reports predicted vs observed — the calibration loop (§7).

## 2. Worked examples (golden values, METHODOLOGY §6)

| PR | Basis | Before → after (kgCO2e/yr) | Delta | Gate result |
|---|---|---|---|---|
| **G5** adds an ASG of 2 × g5.2xlarge, us-east-1, always on | assumed: CPU and GPU 50% (band 10–90%) | 0 → 683.517 (263.097–1103.937) | **+683.5** | ❌ acknowledgement required; suggests a schedule if the environment allows it |
| **G6** scales `legacy-worker` 6 → 10 × m5.2xlarge | observed 60% CPU; work held constant → 36% | 393.593 → 452.788 | **+59.2** | ✅ with warning; suggests Graviton (m7g.2xlarge × 10 → 220.571, **−232.2** vs the PR) |
| **G7** moves `nightly-etl` eu-west-2 → eu-north-1 | observed 80% CPU, 2 h/day | 27.446 → 0.720 | **−26.7** | ✅ pass; notes that a region move needs data-governance sign-off |
| EmissionGate's own GPU-schedule PR | observed | 401.484 → 143.388 | **−258.1** | ✅ pass — same engine, so this is a consistency check, not an independent one |

## 3. Pipeline

```
PR event (*.tf changed)
  → Planner      scope = changed files, budget for this check
  → Diff Collector  plan the target branch, and what merging gives (tofu plan -refresh=false -out, tofu show -json),
                    pair resources by address: added | removed | changed (carbon-relevant attributes)
  → Quantifier   energy and emissions for both sides; observed utilisation where telemetry exists,
                 assumption bands where it doesn't; provenance and tier on every figure
  → Strategist   thresholds and flags from policy; suggestions from patch templates on head resources
  → Validator    render each suggestion onto head, tofu plan; repair ≤ 3 (rule-based in CI)
  → Reporter     one sticky comment, the check result, ledger artifact, prediction record
```

### 3b. Plans made elsewhere (plan-JSON mode, ADR-0031)

`gate --plan-json` reads one plan made against real state, and `--base-plan` with `--head-plan` compares
two. They replace the first two steps of the Diff Collector: the gate then runs no OpenTofu and no code from
the pull request. The rest is the same, except that there are no suggestions, because the gate cannot plan
them. How to use it, with recipes: [PLAN_JSON.md](PLAN_JSON.md).

### 3c. Several projects (ADR-0039)

A project is a directory that is planned on its own, perhaps with a workspace and variable files. The gate evaluates every
project whose code, modules or variable files the pull request changes, and posts one comment with a section for each.

- **Which projects there are:** those listed in the configuration ([CONFIGURATION.md](CONFIGURATION.md)). Without a list,
  the top directory and every directory with a provider, backend or cloud block that no other directory calls as a module.
- **Thresholds apply to the total** of the pull request.
- **If one project cannot be evaluated, the check is "not evaluated"** and the other sections are still shown. If their
  increase needs an acknowledgement, the check says that instead. An acknowledgement alone does not make the check pass while a
  project is unread.
- **Changed code that no project uses** makes the result "not evaluated", unless the projects are listed; then it is a note. Below an
  organisation's file it is "not evaluated" also with a list (ADR-0047).
- **Not available with several projects:** observed loads from telemetry. A directory that several projects use gets no
  suggestions.
- Each project takes two plans. A file outside a project that its code reads by a computed name is not noticed.

### Carbon-relevant attributes

Resources are read in every module. Instances of one resource (`count`, `for_each`) are one row with their
number when they are alike, and separate rows when they are not.

| Resource | Attributes read | Delta comes from |
|---|---|---|
| `aws_launch_template` + `aws_autoscaling_group` | `instance_type`, `desired_capacity` within `min_size` and `max_size`, `region` | type, count, region |
| `aws_autoscaling_group` with a mixed instances policy | the types of its overrides and their weights; types chosen by requirements are "not quantified" | types, count, region |
| `aws_autoscaling_schedule` | `recurrence`, `time_zone`, `desired_capacity` within its `min_size` and `max_size`, `end_time` | the size at each time of the week |
| `aws_instance`, `aws_spot_instance_request` | `instance_type`, or its launch template's; `region` | type, region |
| `aws_eks_node_group` | `instance_types`, or its launch template's; `desired_size` | types, count |
| `aws_ecs_service` + `aws_ecs_task_definition` | on Fargate: `cpu`, `memory`, architecture, `desired_count`. On EC2 its instances are counted, so it is "not assessed", and a move between the two is "not quantified" | task size, count |
| `aws_db_instance` | `instance_class`, `multi_az` (a second instance) | class, count |
| `aws_rds_cluster`, and cluster instances of Aurora, DocumentDB and Neptune | `db_cluster_instance_class` (three instances); `instance_class`. Serverless capacity is "not quantified" | class, count |
| `aws_elasticache_cluster`, `aws_elasticache_replication_group` | `node_type`, number of nodes, or shards and replicas | type, count |
| `aws_opensearch_domain`, `aws_elasticsearch_domain` | data, master, coordinator and warm nodes (warm types have no figure in CCF) | types, counts |
| `aws_redshift_cluster`, `aws_msk_cluster` | node type and number | type, count |
| `aws_sagemaker_endpoint` + its configuration | each variant's instance type and count | types, counts |
| `aws_ebs_volume` | `size`, `type` | storage |
| Lambda, S3, serverless caches and warehouses | — | "not assessed": their energy follows their use, which a plan does not say |
| anything else | — | listed as "not assessed" |

Where a group may run several types, the figure is their mean and the range covers each of them (METHODOLOGY §3b,
ADR-0038). On the examples of 18 public module repositories, over 90% of the EC2, Auto Scaling, RDS and EBS resources get a
figure (`tests/corpus`, ADR-0037).

A group often names its launch template through a local, an output or a `dynamic` block, which a plan does not show.
For a template made in the same plan, the gate then takes the one the module makes or is given, and only when all it could
be have the same type (ADR-0037). This is an inference. It can be wrong for a module that makes a template for something
else and is given the group's own in an argument whose name does not mention a template. It can also be wrong for a module called
with `for_each` over an object in which some groups take a template from the plan and others from somewhere else: a plan
lists the references of all of them together.

Region comes from the resource itself when the plan has it (its `region` attribute or ARN), then from its
provider: a constant region, a variable the plan has a value for, or the one region the provider's other resources
are in. A variable counts only if the code says exactly `var.NAME`. The availability zone
comes last. If none settles it, the resource is "not quantified", and the comment says that a move to
another region would not show. A value the plan does not
give is never replaced by a default: a group pinned to an older launch template version is "not quantified" too, and
so is a node group without `instance_types`, although AWS has a default. A change that moves no figure, to a tag or a disk size, is listed as "not assessed".

## 4. Projection rules (METHODOLOGY §3b)

- **Existing resource, telemetry available** → observed utilisation from the look-back window.
- **Capacity change** → total work held constant: `u_new = min(1, u_old × count_old / count_new)`.
- **Instance type change** → `u_new = min(1, u_old × vcpu_old / vcpu_new)` (same rule as `rightsize`).
- **New resource, no telemetry** → CPU at CCF's default 50% (`default_cpu_utilization`), or at the baseline of a
  burstable type (`t3.medium` 20%); GPU at 50% (no published default — stated as an assumption); shown as a
  range from 10% to 90%, or from the baseline when that is lower. A changed resource has the load of its
  present type on both sides.
- **Schedules** → hours on from `aws_autoscaling_schedule` recurrences; none means 24×7.
- **Region** → annual tier (the same basis as sweep totals).
- **Removed resource** → its current energy becomes a negative delta.

## 5. Failure handling

Each of these has a code, in the comment, the check, the evidence and the Action's output `reason`: [OPERATIONS.md](OPERATIONS.md#reasons).

| Failure | Response | Check |
|---|---|---|
| a given plan file is missing, refused or incomplete | comment "not evaluated" with the reason; nothing from the plan is quoted | ❌ fail (`gate.not_evaluated_conclusion`) |
| one of several projects cannot be planned or read | its section says why, the others are shown; an acknowledgement does not cover it | ❌ fail (`gate.not_evaluated_conclusion`), or "acknowledgement required" if the rest needs one |
| plan fails on base or head | comment "not evaluated" with OpenTofu's `Error:` lines, stderr tail in the ledger | ❌ fail (`gate.not_evaluated_conclusion`) |
| instance type or region not in the factors file, or an accelerator without power figures (`inf`, `trn`, …) | resource listed as "not quantified"; coverage shown | follows thresholds on what was quantified |
| no telemetry for a changed resource | treated as new: assumption band | as computed |
| provider mirror missing in CI | job fails loudly — a configuration error, not a carbon result | fail |
| GitHub limits the gate, or does not answer | waits as GitHub says and tries again, at most 4 minutes in a run ([OPERATIONS.md](OPERATIONS.md#when-github-is-slow-limits-us-or-fails), ADR-0060) | — |
| the comment could not be posted | the job log carries the full comment | unaffected; with `report: comment` the job ends with exit code 2 |
| evaluate artefact missing, malformed, or for another commit or repository | publish refuses it, ledgered; no comment | ❌ fail (fail closed, as a crashed job did before) |
| PR's current head is not the evaluated commit | nothing published (the newer push has its own run); ledgered | a required check stays pending |
| the PR cannot be looked up | nothing published; ledgered; exit code 2 | a required check stays pending |
| PR changes anything under `.github/` | evaluation not trusted (the PR's own workflow files ran it); ledgered; no comment | ❌ fail — a maintainer merges workflow changes on their own |
| PR targets a branch other than the default, or another open PR on the same commit does, or changes `.github/` | the check is per commit, so it cannot be trusted; ledgered; no comment | ❌ fail (ADR-0022) |
| the check could not be written | ledgered; the job ends with exit code 2, whatever the result is | an older check of this commit stays, or a required check stays pending |
| the platform does not say who accepted, or whether they may | ledgered; nobody has accepted, and the comment says so | ❌ fail |
| resource protected, or without a required tag | no suggestion, noted in the comment; it is still measured (ADR-0033) | unaffected |
| suggestion fails its plan, or its plan does not have the effect the figure is for | suggestion dropped, noted in the ledger (ADR-0040); the next one is tried, at most 12 in a run (ADR-0062) | unaffected |

### On the changed lines

The check also has annotations: each resource's figure on the first line the pull request adds to it, or to
its launch template or schedule, at most 50, the largest first. Removed resources, and values set elsewhere
(a variable, a module's input), have none; they are in the comment and the evidence (ADR-0032). `report` chooses the
comment, the check or both.

## 6. Security

- **Two steps, so no token ever shares a process with planning (E1).**
  - *Evaluate* (`emissiongate-gate.yml`, on `pull_request` and `pull_request_review`): `contents: read`
    only and no `GITHUB_TOKEN`. `emissiongate gate --ci --config-from-base` plans the target branch and what merging gives, and
    writes `evaluation.json` (`GateEvaluation`, DATA_CONTRACTS), uploaded as `emissiongate-gate-<PR>`.
  - *Publish* (`emissiongate-publish.yml`, on `workflow_run`): the definition always comes from the
    default branch, and it never checks out or runs PR code. `emissiongate gate-publish` reads the
    artefact as untrusted data: size cap (32 MiB and two million values), strict schema with extra fields refused, bound to
    the event's `workflow_run.head_sha` and repository; the PR number is used only if the API says
    that PR's head is this commit, and is refused when the PR changes `.github/`, since then its
    evaluate run used the PR's own workflow. This is asked before the artefact is read, so its PR
    number cannot avoid it. Every open PR on the commit must target the default
    branch (`--base-branch`) and leave `.github/` unchanged, because a check run belongs to the
    commit. Non-finite or negative figures are refused. It
    re-derives the status in `core/verdict.py` with the default
    branch's configuration, never accepts an acceptance from the artefact, looks up the
    acknowledgement itself, re-renders the comment from the data, and sets the check run
    `EmissionGate / carbon` (`checks: write`). It keeps its own ledger with the artefact's SHA-256.
  - Fork PRs work the same way. Make `EmissionGate / carbon` the required check, not the evaluate job.
  - `gate --ci --post` (one job) still works but warns: it holds the token while planning.
- **Screen before planning (ADR-0023).** Every file OpenTofu loads — `.tf`, `.tf.json`, `.tofu`,
  `.tofu.json` and auto-loaded variable files, in every directory — is read by a fail-closed HCL reader
  (`core/hclparse.py`) and must pass an allowlist (`core/safety.py`): allowed block types and AWS
  provider settings (none that undo the gate's offline override), local modules, pure built-in
  functions, and file functions only on visible paths inside the configuration, with `templatefile()`
  templates screened too. Anything else, or a file the reader cannot read with certainty, makes the PR
  "not evaluated". The reader is checked against the real `tofu` parser
  (`tests/security/test_hcl_differential.py`).
- `tofu init -plugin-dir` from the vetted mirror means only the AWS provider is available. Untrusted HCL in
  a PR cannot pull in the `external` data source or any other provider that executes programs at plan time.
- **Sandboxed planning (ADR-0024).** Provider settings are the gate's: it writes
  `emissiongate_offline_override.tf` into the root of each planned copy, which sets dummy keys and the
  `skip_*` flags on every root `provider "aws"`. A PR's provider block written for real AWS (just a
  `region`) therefore plans offline; the region stays the PR's, since the carbon figure depends on it.
  tofu inherits an allowlisted environment with an empty home and CLI config, and its inputs are
  read-only. Dummy AWS keys and a disabled metadata service in that environment back up the override.
  In the reference workflow the evaluate step runs in `scripts/sandbox.sh` (ADR-0025): no network
  at all, as a dedicated user with no groups, no sudo and no way to gain privileges.
- **The sticky comment is the gate's own.** It updates only a comment its own account wrote, never one
  that merely carries the marker, because whoever wrote a comment can edit it later. People with write
  access can edit any comment, so rely on the check run. They could forge that too, from a workflow on
  a branch of their own, until its source or `.github/**` is protected (THREAT_MODEL B5.12).
- Dummy credentials and `-refresh=false`: planning never contacts AWS.

## 7. Calibration loop — predict on the PR, verify after deploy

**What is kept.** Each gate run writes `runs/<run_id>/prediction.json` (`GatePrediction`,
DATA_CONTRACTS) next to `ledger.sqlite`. The workflow uploads the run directory as the artefact
`emissiongate-gate-<PR>`, kept for 90 days (`retention-days`). The record is keyed by PR number and **head SHA**: the
gate runs on `pull_request` and never sees the merge commit, and squash or rebase merges create a new SHA.

**How to get it back** (ADR-0068):

```bash
emissiongate sync-feedback --repo OWNER/NAME --predictions predictions/   # GITHUB_TOKEN with Actions: read
```

For each pull request that was merged in the last 90 days it takes the prediction for the commit that was merged:

1. The artefact `emissiongate-gate-<PR>` of that commit says which run evaluated it. The pull request's own workflow made it, so nothing else in it is used.
2. The prediction comes from `emissiongate-publish-<run>`, and only if GitHub says that a `workflow_run` event started the run that made it, and that its workflow is `emissiongate-publish.yml`: such a run always uses the default branch's file. If yours has another name, give it with `--publish-workflow`. What `publish` refused is not taken.
3. The record must be as its evidence says, and for this repository, pull request and commit. It is saved as `predictions/<PR>-<commit>/prediction.json`.

The result is in `feedback.json`: `fetched`, `here_already`, `no_prediction`, `prediction_expired` or `unusable`.

**Comparing** (built, ADR-0045). `emissiongate calibrate` reads files only. It needs no token and no network:

```bash
emissiongate calibrate --predictions predictions/ --deployed deployed.json --out calibration/
```

- `predictions/` has the unpacked artefacts. Every `prediction.json` in it is read. If the gate ran again for a commit, the last one counts.
- `deployed.json` says when each commit was deployed, for example `{"<head commit>": "2026-12-01T10:00:00Z"}`. Your deploy job writes it.
  Hours before that are not used, nor hours after the next deploy of the same resource. A commit that is not in it is listed as
  `not_deployed`.
- The telemetry is the gate's: `$EG_DATA_DIR/metrics/` ([Measured loads](METRICS.md)). It needs 500 hours after the deploy
  (`policy.yaml → thresholds.min_datapoints`), about three weeks.
  `running` is the number of instances. Count a Multi-AZ database once. A type with a GPU needs the `gpu` series.

The result is `calibration.json`, with a ledger. It has a row for each resource, and the median error by basis. What the numbers mean:
[METHODOLOGY.md §3d](METHODOLOGY.md#3d-was-the-prediction-right).

**Expiry is a hard limit.** GitHub deletes artefacts after at most 90 days on public repositories, and
from 1 October 2026 check runs follow the same retention. So `sync-feedback` must run within 90 days of
merge; a prediction that expired is listed as `prediction_expired`, never dropped silently. The PR
comment, the `eg/carbon-accepted` label and the acknowledging review are not Actions data and do not expire, so the human
acceptance record outlives the artefact. To keep all of it, copy the evidence to a store of your own ([EVIDENCE.md](EVIDENCE.md#sign-it-and-keep-it)).

This is the evidence for — or against — the 50% default for new resources, and the place to tune it
per environment later.

## 8. Footprint of the gate itself

No LLM in CI: decisions use the rule-based defaults and the comment uses the deterministic template. The
check is a plan of two configurations and some arithmetic — seconds of CPU per PR. The provider mirror
is restored from the Actions cache, so no PR re-downloads the AWS provider. Energy on hosted runners can
only be estimated (no hardware counters) and is reported as such in the comment footer. Run locally with
`make gate` and a local model, the same check can add LLM narrative; the numbers do not change.

## 9. Related work

Carbonifer estimates carbon from Terraform plans; Infracost puts cost estimates in pull requests.
EmissionGate's gate differs in four ways: observed utilisation for changed resources instead of nameplate
assumptions, validated lower-carbon suggestions from shared templates, a human acknowledgement step with
an audit trail, and calibration of its own predictions by the sweep. Neither tool's code is used.

## 10. Limitations

- Assumed utilisation for new resources is the weakest number the system publishes — always a range,
  always labelled, and calibrated after deploy rather than defended up front.
- On the synthetic estate, calibration compares one model against telemetry generated by another
  model. It proves the loop works, not that the 50% default is right. Only real telemetry can do that.
- Predictions live in Actions artefacts, which expire after 90 days on public repositories (§7), unless you [keep the evidence](EVIDENCE.md).
- Plans run against empty state: the gate compares configurations, not live infrastructure.
- Only resource types and regions in the factors file are quantified; the rest are listed, not guessed.
