# Running EmissionGate

For whoever looks after the check in an organisation: what each result means to a program, how it behaves when GitHub does not, and how to watch it. What to do
when something is wrong: [RUNBOOKS.md](RUNBOOKS.md).

## Reasons

When there is no result, or only a part of one, the comment, the check, `gate_result.json`, `evidence.json` and the Action's output `reason` have a code. A sentence
beside it says what exactly. The sentence may change with any version; a code changes only like an exit code ([ADR-0021](adr/0021-support-matrix-and-compatibility.md)).

**`status` is `not_evaluated`** (or `ack_required`, if a part could be evaluated and is too much). The pull request or the configuration has to change:

| `reason` | Meaning | What to do |
|---|---|---|
| `plan_failed` | OpenTofu cannot plan the code without network and state | fix the error, or give the gate [a plan of your own](PLAN_JSON.md) |
| `plan_unusable` | a given plan file is missing, broken, incomplete, too large or of another format | look at the job that makes it |
| `plan_missing` | a project changed and has no plan that is certainly its own | [one plan for each project](PLAN_JSON.md#which-plans-to-give-it) |
| `unsafe_configuration` | the code has something the gate does not plan, such as a remote module | [a plan of your own](PLAN_JSON.md) |
| `no_configuration` | a listed project has no code | correct [`projects`](CONFIGURATION.md#several-projects) |
| `unlisted_change` | changed code belongs to no listed project | add it to [`projects`](CONFIGURATION.md#several-projects) |
| `too_many_projects` | more than 200 projects changed | split the pull request |
| `not_mergeable` | it is not known what merging gives: there are conflicts, or the checkout has only a part of the history, or git is older than 2.41 | merge the default branch into yours; `fetch-depth: 0` in the checkout step |
| `ceiling` | a budget of the policy was used up, such as `max_wall_seconds` | split it, or raise the budget |
| `low_coverage` | fewer figures than [`gate.min_coverage`](CONFIGURATION.md) asks for | look at "not quantified" in the comment |
| `nothing_quantifiable` | none of the changed resources has a figure | the comment says why for each |
| `several` | projects failed for different reasons | each project's section has its own |

**There is no result, or it did not reach the pull request.** `status` is `refused`, except in the last two rows:

| `reason` | Meaning | What to do |
|---|---|---|
| `configuration_refused` | the repository's or the organisation's file cannot be used | `emissiongate config validate`; [runbook](RUNBOOKS.md#the-check-is-red-for-everyone) |
| `untrusted_input` | the workflow points at a file that a pull request can change | correct the workflow |
| `evaluation_unusable` | the first job left no usable result, or one for another commit | read that job's log; run it again |
| `workflow_untrusted` | the pull request changes `.github/`, targets another branch than the default, or shares its commit with one that does | a maintainer reviews the workflow change and merges it on its own |
| `platform_unavailable` | GitHub did not answer a question the result depends on | [runbook](RUNBOOKS.md#github-is-down-or-limits-us) |
| `check_not_written`, `comment_not_written` | GitHub did not take the result. `status` has the result itself, or `refused` if there is none | the same runbook; the result is in the job's log and its artefact |
| `head_moved` | `status` is `stale`: a newer push has its own run | nothing |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | it ran, and nothing speaks against going on |
| 1 | it ran, and the answer is no |
| 2 | it did not run, or not to the end: a wrong option, a file that cannot be used, a platform that does not answer, an error in the program |

| Command | 1 means |
|---|---|
| `gate` | with `--post`: the check fails |
| `gate-job` | a person has to accept the increase, or nothing could be evaluated and the policy does not say `neutral` ([other pipelines](PIPELINES.md)) |
| `gate --local` | with `--strict`: the check would fail |
| `gate --replay`, `evidence verify`, `ledger verify` | it is not as it was written |
| `gate-publish` | the check fails, or the evaluation was refused and the check says so |
| `policy test` | a case came out other than expected |
| `score` | a trap was not refused |
| `run`, `report`, `prices`, `calibrate`, `reconcile` | it could not be done. They used 1 before this table existed, and keep it |

A job that ends with 2 is red as well. So nothing that went wrong looks like a pass.

## When GitHub is slow, limits us or fails

- **Reads and updates** are tried four times, with longer pauses and some chance in them, so that many jobs do not come back at once.
- **Limits.** GitHub says how long to wait, by `Retry-After` or by the time its limit ends, and the gate waits that long. If GitHub does not say, it waits a minute.
- **At most four minutes of waiting in one run.** If it would be longer, the job stops at once with exit code 2, instead of holding a runner.
- **Never twice.** If the answer to a new comment or a new check gets lost, the gate looks for it before it sends it again.
- **An open question is never a yes.** Who accepted, which files changed, whether the pull request has moved: without an answer, the check fails or nothing is published.

The workflow's token may make 1,000 requests an hour for each repository. One run makes about ten, more on a pull request with many comments, files or reviews. On the other platforms it works the same way, with what they answer: `Retry-After`, and `RateLimit-Reset` on GitLab. The event `github.usage` (`gitlab.usage`, `azure.usage`, `bitbucket.usage`) in the ledger has the
requests, retries and seconds waited of each run. Why it works this way: [ADR-0060](adr/0060-github-api-behaviour-and-errors.md).

## Speed and size

| | Budget or limit |
|---|---|
| a pull request that changes one project | under 60 seconds |
| a plan with 10,000 resources, read, judged and published | under 60 seconds, at most 1.5 GiB of memory |
| projects planned at the same time | 4, and not more than there are processors |
| a plan file | 256 MiB |

A limit of your own: `ceilings` in a [whole policy](CONFIGURATION.md#replacing-every-default). Why these: [ADR-0062](adr/0062-speed-and-size.md).

## Logs

The job's log is written for people. For a program, set `EG_LOG` on the step:

```yaml
      - uses: MohdJaved01/emissiongate@…
        env:
          EG_LOG: json
```

Each event of the ledger is then also a line of JSON on standard error, while the run goes on. It has what kind of step it was, how long it took, its status and its numbers. It does **not** have
names of people, repositories or resources, reasons, error texts or paths: those are in the ledger. Everything on standard error, with or without this setting, goes through a filter
that removes tokens, keys and the values of the environment's secrets.

## Metrics and OpenTelemetry

Nothing is sent and there is no server to ask. Make metrics from the runs' artefacts:

```bash
emissiongate evidence export runs/* --out runs.jsonl                    # everything, for a log system
emissiongate evidence export runs/* --format otlp --out spans.jsonl     # OpenTelemetry spans, without names
```

For a report over weeks, `emissiongate evidence summary runs` adds the runs up, without names ([pilot guide](PILOT.md#measure), from 0.7.1).

The first line of each run in `runs.jsonl` has `metrics`: seconds, plans, changed and quantified resources, errors, requests to GitHub, and the energy of the check with its label. `spans.jsonl` is in
[OpenTelemetry's file format](https://opentelemetry.io/docs/specs/otel/protocol/file-exporter/), which a collector can read. That format is still marked as in development.

Worth watching:

| Watch | Because |
|---|---|
| the share of runs with a `reason_code` other than `head_moved`, by code. Not by `status` alone: a `pass` that could not be written is a `pass` with `check_not_written` | a jump means that something broke the check, not that people changed more |
| `runtime_seconds`, the 95th percentile | the budget is 60 |
| `platform_waited_s`, `platform_rate_limited` | the token's limit is near |
| `resources_quantified` of `resources_changed` | what the check does not see |
| `accepted_how` is `break_glass` | each one deserves a look |

## Updates

- **Read the [changelog](../CHANGELOG.md) first.** Before 1.0 a minor version may break something, and says so there.
- **Change both workflows in one pull request.** They run the same version then. That pull request changes `.github/`, so its own check fails (`workflow_untrusted`), and a maintainer merges it.
- **What the version before wrote stays usable**: configuration files, evaluations that wait to be published, runs to verify, export or replay. A test holds this for the previous minor
  version ([ADR-0063](adr/0063-upgrades.md)). Replaying needs the same factors and methodology; if those have changed, the error names the image to use.
- **A key with a new name** goes on working for at least one minor version. The comment and `emissiongate config validate` say what to change.
- **The other way round there is no promise**: an older version refuses keys and evaluations it does not know. See [rolling back](RUNBOOKS.md#take-back-a-version).
