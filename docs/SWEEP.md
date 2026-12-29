# The sweep

The second mode of EmissionGate, for people who want to try or change it. The sweep looks at infrastructure that already runs, finds what wastes energy, and drafts the fix as a pull request.

> **This is a first version.** It works on the made-up estate, and nobody has tried it on [their own infrastructure](#your-own-infrastructure) yet. It drafts pull requests as files, and [opens them](#open-the-pull-requests) only if you say so. To check pull requests, use the [gate](QUICKSTART.md).

![Two modes, one engine](img/architecture-overview.png)

It reads a plan, metrics, prices and OpenTofu code, computes kWh and kgCO2e for each resource, refuses what a guardrail protects, ranks the rest by carbon, and writes a fix from a fixed set of templates. It drafts a pull request
only if `tofu plan` works on it. No code path can change infrastructure.

## Setup

Runs on Linux, macOS or **Windows via WSL2 (Ubuntu 24.04)**. Nothing is deployed and no cloud account is
needed.

| Need | Version | Install |
|---|---|---|
| Python | 3.12+ | Ubuntu 24.04: `sudo apt install python3-venv python3-pip` |
| make, git | any | `sudo apt install make git` |
| OpenTofu | 1.8+ | [opentofu.org/docs/intro/install](https://opentofu.org/docs/intro/install/) |
| Ollama + `gpt-oss:20b` | optional, for the LLM tier | [ollama.com](https://ollama.com); about 14 GB, needs ~16 GB free RAM |

```bash
git clone https://github.com/MohdJaved01/emissiongate && cd emissiongate
make setup        # virtualenv, dependencies, .env from .env.example
make providers    # AWS provider once into .tofu-providers/ — after this, runs need no network
```

**Native Windows** ([ADR-0017](adr/0017-native-windows-build-linux-ci-referee.md)) — no WSL or `make` needed, PowerShell:

```powershell
winget install astral-sh.uv OpenTofu.Tofu   # optional: winget install Ollama.Ollama
uv venv --python 3.12 .venv
uv pip install --python .venv --require-hashes --only-binary :all: -r requirements\dev.txt -r requirements\build.txt
uv pip install --python .venv --no-deps --no-build-isolation -e .
pushd src\emissiongate\data\tofu; tofu providers mirror ..\..\..\..\.tofu-providers; popd
.venv\Scripts\emissiongate estate --seed 42
.venv\Scripts\emissiongate run --mode offline --seed 42 --approve
.venv\Scripts\emissiongate score
.venv\Scripts\emissiongate run --mode local --seed 42 --approve   # with Ollama + gpt-oss:20b
```

GitHub Actions on Ubuntu runs the real `make` targets on every push (`.github/workflows/ci.yml`).

## Run

```bash
make demo-offline   # generate the synthetic estate (seed 42) and run the sweep — no LLM, no keys
make score          # precision, recall and trap violations against the seeded ground truth
```

Open `runs/<run_id>/report.html`. Then, optionally, with the local model:

```bash
ollama pull gpt-oss:20b
make demo           # same pipeline; the model chooses parameters and writes PR narrative
```

## What you will see

| Output | Content |
|---|---|
| `runs/<id>/report.html` ([sample](sample-run/report.html)) | per-resource kgCO2e with provenance, carbon vs cost ranking, refused and advisory items with reasons, PR drafts, the agent's own energy and kgCO2e |
| `runs/<id>/prs/*.md` ([sample](sample-run/prs/gpu-inference.md)) | each PR body as it would appear on GitHub |
| `runs/<id>/ledger.sqlite` | every state transition, tool call and LLM call with tokens and timings |
| `runs/<id>/evidence.json` | the hash of everything the run left, so a later edit is found ([how](EVIDENCE.md)) |


## Your own infrastructure

The sweep needs no cloud account and no network, only files that you make:

1. **A plan of your default branch**, made against real state, as for [the gate](PLAN_JSON.md): `tofu plan -out p`, then `tofu show -json p > plan.json`. It has secrets in plain text. Keep it outside the repository, and delete it afterwards.
2. **Metrics**: [Measured loads](METRICS.md) says how to get them from CloudWatch or Prometheus. The sweep never assumes a load, so a resource without them gets no figure.
3. **Prices**, if you want the cost: a [`prices.json`](USING_THE_GATE.md#prices). Without it the cost is "unknown".

```bash
export EG_DATA_ORIGIN=customer
export EG_DATA_DIR=~/sweep-data          # has metrics/ and prices.json
export EG_ESTATE_DIR=~/code/infra        # the directory that was planned, checked out at that commit
emissiongate run --mode offline --plan-json ~/sweep-data/plan.json --approve
```

Start it from a directory outside the repository; inside it, it stops. It reads no `.env` here and no `policy.yaml` next to you, only what you export, and it stops if metrics, prices or [providers](LOCAL.md) (`EG_TOFU_PLUGIN_DIR`) are inside the repository: anybody with a commit there could change them.

It reads the code from the commit that is checked out, not from the disk, so a file that is not committed does not count. The repository's `.emissiongate/config.yml` applies as in the gate.

Then open `runs/<run_id>/report.html`. It lists each resource without a figure, and the reason:

- **A change was not applied.** The code is then not what runs, so a fix of the code would start from the wrong size.
- **The metrics** are missing, too old, or of another origin or resource.
- **It is of a kind** that the sweep does not read yet. It reads Auto Scaling groups, instances, databases, volumes and buckets.

**Some resources get a figure, but no pull request.** The report names the best change and what it saves, and somebody has to make it by hand:

- it is in a module, whose code may be used for other resources too;
- its instances differ, but have the same code;
- another resource has the same name, or it is not certain where it is written.

A resource without the tags that the [policy](POLICY_COOKBOOK.md) requires is never changed. A schedule is only suggested for a group that has the same size in nearly all of its active hours, because it sets one size.
A fix is only drafted if the code can be planned without your cloud, with the AWS provider alone, and if the gate's [safety check](GATE.md) allows its code. Otherwise the report has the figures and says so.

**If a limit stops it**, or somebody kills it, start it again with the same command and `--resume <run_id>`. It is a new run with a new budget. It takes the fixes that the first one had finished, unless something has changed that matters to them.

## Open the pull requests

`run` never needs a token. A second command opens the drafts of a finished run. It plans and computes nothing, so what you read in `runs/<run_id>/prs/` is what it opens.

**1. Allow it in the repository**, in `.emissiongate/config.yml` on the default branch:

```yaml
version: 1
sweep:
  pull_requests: true
  max_open: 3          # at one time
  max_per_week: 5
  quiet_hours:         # nothing is opened then
    - {time_zone: Europe/Berlin, days: [fri], start: "12:00", end: "08:00"}
```

Without `pull_requests: true` in the repository's own file nothing is opened. An organisation can switch it off for all its repositories with `pull_requests: false`, and set limits that no repository can raise ([all keys](CONFIG_REFERENCE.md#sweep)).

**2. Open them:**

```bash
git -C ~/code/infra fetch origin                      # it needs the default branch as it is now
export GITHUB_TOKEN=...                               # contents and pull requests: write
emissiongate deliver runs/<run_id> --repo OWNER/NAME --checkout ~/code/infra
```

It lists what it will open and asks you. In GitHub Actions a person approves the job instead: put it in an [environment](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-deployments/reviewing-deployments) with required reviewers, and name that with `--environment`. The token also needs *Actions: read* then, to ask who approved. Somebody else than who started the job should: turn on *Prevent self-review*. If you start the same run again, nothing is opened, because GitHub keeps the old approval. Start a new one.
Take the token of a GitHub App: GitHub starts no workflows, so also not the gate, on a pull request that `github.token` opened.

It opens nothing, and says why, if

- the run is older than seven days, or was changed;
- the planned directory, a module or the policy has changed on the default branch since the run;
- a suppression covers the fix now;
- the text of a draft does not show the whole change, for example because it is very long;
- a fix for the same resource was merged in the last 35 days, because the loads are partly from before it;
- a pull request for the same fix is open, or somebody closed one without merging it. To get that one again, reopen it.

Each fix is one branch, `emissiongate/…`, and one pull request. It never merges, approves or pushes to a branch of yours. The record is `runs/<id>/delivery.json`, with [evidence](EVIDENCE.md) as for every run.

**3. See what became of them:**

```bash
emissiongate sync-feedback --repo OWNER/NAME
```

`feedback.json` has what was proposed and what was merged, apart. Neither is a measured saving: for that, [compare with the load afterwards](GATE.md#7-calibration-loop--predict-on-the-pr-verify-after-deploy).

When you close a pull request that you do not want, label it `eg/false-positive`, `eg/needs-context` or `eg/wrong-fix`. Then `sync-feedback --propose --checkout ~/code/infra` opens one pull request that adds a [suppression](CONFIGURATION.md) for each, for 180 days.

## With a model

A model is optional. It chooses between options that the rules allow, and writes the paragraph of explanation ([what it sees](compliance/AI_GOVERNANCE.md)). `--mode local` asks one, by default with Ollama on your machine.

To use an endpoint of your company with the OpenAI-compatible API, allow it in the policy. Copy [ours](../src/emissiongate/data/policy.yaml), change this part, and name the copy in `EG_POLICY`:

```yaml
llm:
  providers: [openai_compat]
  hosts: [models.example.com]
```

```bash
export EG_LLM_PROVIDER=openai_compat
export EG_OPENAI_COMPAT_URL=https://models.example.com/v1
export EG_OPENAI_COMPAT_KEY=...            # never in .env
export EG_MODEL_SMALL=...                  # the model's name there, for texts
export EG_MODEL_LARGE=...                  # for choices
```

It has to support JSON schemas and say how many tokens it used. The names, types and regions of your resources go there. Its energy is not measured, and the report says so.

**To compare models**, export the same variables, and run `emissiongate bakeoff --models gpt-oss:20b,qwen3.5:9b@off` in a clone of this repository. It asks each the same twelve questions and applies [our rule](adr/0013-gpt-oss-runtime-model.md). `@off` switches a model's reasoning off.

## Every week, in GitHub Actions

[`emissiongate-sweep.yml`](../examples/workflows/emissiongate-sweep.yml) does all of this on a schedule, in two jobs. It needs EmissionGate 0.8.0 or later.

| Job | Does | Can |
|---|---|---|
| `sweep` | makes the plan, asks CloudWatch for the loads, and runs the sweep | read your state and metrics; not write anything in GitHub |
| `deliver` | waits for a person, then opens the drafts | write in GitHub; it has no access to your cloud |

1. **Make the role** from [`sweep-role.tf`](../examples/aws/sweep-role.tf). It can read one state file and metrics, and nothing else. Every workflow on your default branch that has `id-token: write` can use it. If your code has data sources, add what these read. Put its ARN in the repository's variable `EMISSIONGATE_SWEEP_ROLE`, and the region in `AWS_REGION`.
2. **Copy the workflow** to `.github/workflows/`, and start it by hand once. The artefact `emissiongate-sweep-<number>` has the report and the drafts. If that is all you want, delete the job `deliver`.
3. **To have them opened**, make the environment `emissiongate-sweep`. Give it required reviewers, turn on *Prevent self-review*, and allow it only for the default branch. Then create a GitHub App with *Contents* and *Pull requests: write* and *Actions: read*, install it on this repository, and put its private key in a secret of the environment.
4. **Allow it in the repository's file**, as [above](#open-the-pull-requests).

Whoever approves should read the drafts in the artefact first. They approve all of them. To leave one out, add a [suppression](CONFIGURATION.md) and start the workflow again.

The plan holds secrets in plain text. It stays on the runner, so do not upload it. The artefact has the names of your resources and the code of the fixes: anyone who can read the repository can download it.

Prices are optional. Put `prices.json` where the job can read it, outside the checkout, and give its directory as `telemetry`. On GitHub Enterprise Server, upload and download the artefacts yourself, as in [the steps for the gate](USING_THE_GATE.md#github-enterprise).

## Sample data

`make estate` (run by `make demo-offline`) generates everything from `--seed 42`; the same seed gives
byte-identical files. Generated files are not committed — they appear in `data/` and `.estate/`.

| Data | Content |
|---|---|
| Metrics | hourly, 35 days: how many instances ran and their CPU, GPU and requests; what a bucket stores |
| Prices | synthetic list prices |
| Terraform | 10 resource groups, one `.tf` file each, dummy credentials, plans offline |
| Ground truth | the expected decision for each resource, used by `make score` |

The estate contains real-looking waste — an idle staging GPU fleet, an always-on dev API, x86 workers
that could run on Graviton, an oversized database, an unattached EBS set, a nightly batch — **and three
traps** that look like waste but must be refused: a DR standby, a month-end batch that is idle 27 days
a month, and a regulatory log bucket that must never get an expiry rule. Details:
[SYNTHETIC_ESTATE.md](SYNTHETIC_ESTATE.md).

Coefficients come from Cloud Carbon Footprint (Apache-2.0), vendored at commit `f584c549`
([factors/](../src/emissiongate/data/factors/)). Grid data for time-shifting comes from a committed UK
Carbon Intensity snapshot (CC BY 4.0).

## Results of October 2026

Worked examples from the published coefficients. The test suite reproduces each to 3 decimal places
([METHODOLOGY.md §6](METHODOLOGY.md)).

| Change | Before → after (kgCO2e/yr) | Delta |
|---|---|---|
| Schedule the idle staging GPU fleet (4 × g5.2xlarge) to 60 h/week | 401.5 → 143.4 | **−258.1** |
| Move 6 × m5.2xlarge workers to Graviton (m7g) | 393.6 → 175.0 | **−218.6** |
| Rightsize the reporting database (db.r5.4xlarge → db.r5.xlarge) | 138.8 → 42.2 | **−96.6** |
| Schedule the always-on dev API (12 × m5.large) to weekday 09–19 | 70.6 → 35.9 | **−34.7** |
| Gate: PR adds 2 × g5.2xlarge, 24×7, no history (assumed 50% load, range 10–90%) | 0 → 683.5 (263.1–1,103.9) | **+683.5**, acknowledgement required |
| Gate: PR scales m5.2xlarge 6 → 10; same work spread over more instances (u 0.60 → 0.36) | 393.6 → 452.8 | **+59.2**, warning; suggestion m7g × 10: **−232.2** |

Every figure is an estimate for a made-up estate. The four sweep rows are the four PR drafts of that run; their published deltas add to 608.0, and the
run's own total (608.1) is the sum of the unrounded values.

From the runs of 5 October 2026 on seed 42 (run ids `20261005T090230Z-offline-s42` and `20261005T091433Z-local-s42`;
the local run's report and PRs are in [sample-run/](sample-run/)), Windows laptop, Intel Core
Ultra 9, CPU inference:

| Metric | Offline | Local LLM (`gpt-oss:20b`) |
|---|---|---|
| Precision / recall vs ground truth | 1.00 / 0.80 | 1.00 / 0.80 |
| Trap violations | 0 | 0 |
| PR drafts (all plans passed first attempt) | 4 | 4 |
| kgCO2e/yr in proposed fixes (proposed, not merged) | 608.1 | 608.1 |
| Agent energy per run (CodeCarbon) | 0.000360 kWh, **estimated** | 0.005228 kWh, **estimated** |
| Agent gCO2e per run (I = 713 g/kWh, CodeCarbon, India) | 0.26 g | 3.73 g |
| LLM calls / tokens / fallbacks | 0 / 0 / 0 | 8 / 6,624 / 0 (8 of 8 schema-valid first try) |

Recall is 0.80 because the fifth "act" resource, the nightly ETL, saves only 0.035 kgCO2e/yr by
time-shifting on the committed London snapshot — below the 5 kg threshold, so it is reported as an
advisory instead of a PR. Energy is labelled **estimated**: CodeCarbon reads CPU energy from hardware
counters on this laptop (Windows EMI) but models RAM power (45–62% of the total). The model added about
0.005 kWh per run and chose the same parameters as the rules; on this estate its value is the
narrative, not different decisions. These runs were launched by the coding agent on the build laptop,
not in a sandbox; a human-run `make demo` produces the same report for independent figures.

Per-resource figures are tens to hundreds of kgCO2e per year. That is what the coefficients say, and the
project reports it as it is rather than extrapolating.

## What limits the agent's own energy use

These are design choices, not a claim that the tool is good for the environment ([what may be said with the figures](compliance/CARBON_CLAIMS.md)).

- Every number comes from deterministic code; the model only chooses among allowed options and writes
  prose, so it runs rarely and briefly.
- One local open-weight model, OpenAI's `gpt-oss-20b` (Apache-2.0, about 3.6B active parameters per token),
  with low reasoning for narrative and medium for patch decisions — its energy is inside the
  measurement, not assumed.
- No LLM in CI: the gate is two offline plans plus arithmetic (about 30 s of tofu on a laptop).
- Fixed templates instead of generated code; hard budgets on calls, tokens, repairs, time and PRs.
- An offline mode with the same pipeline, so the LLM's marginal value and marginal energy can be compared.
- Nothing deployed: one process that runs and exits; providers come from a local mirror, not re-downloaded.

## Status: built vs designed

The design covers more than the code does. This table says which is which. What came after the hackathon is in
[ENTERPRISE_READINESS.md](ENTERPRISE_READINESS.md).

| Capability | Milestone | Status |
|---|---|---|
| Synthetic estate with traps and ground truth | M2 | built — byte-identical per seed, plans offline |
| Energy and emissions model, golden values G1–G7 | M3, M6.5 | built — G1–G4 (M3) and G5–G7 (M6.5) tested to 3 decimals |
| Guardrails, carbon ranking, five fix templates, `tofu plan` validation | M4–M5 | built |
| Sweep end to end, offline, with PR drafts, report and scoring | M6 | built |
| Agent's own energy and kgCO2e in the report (CodeCarbon) | M10 (part) | built — labelled estimated (RAM is modelled) |
| PR gate in GitHub Actions with comment, check and acknowledgement label | M6.5 | built |
| PR gate on plans made elsewhere, OpenTofu or Terraform (plan-JSON mode) | E2 | built |
| Local LLM for parameter choice and PR narrative, offline fallback | M7 (part) | built (scan planning and classification not built) |
| Model bake-off (gpt-oss vs Qwen, measured) | M1.5, E11 | built, `emissiongate bakeoff`; nobody has run it yet |
| Opening pull requests, and learning from rejection labels | M8, E11 | built, `emissiongate deliver` and `sync-feedback`; not yet tried on a customer's repository |
| Live UK grid API (a committed snapshot is used instead) | M9 | snapshot fetcher built and one real snapshot committed; live tier at run time not built |
| Calibration of gate predictions against observed load | M10 (part) | built, `emissiongate calibrate`; not yet tried on a real deployment |
