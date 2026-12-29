# Configuration reference

Every key of `.emissiongate/config.yml`, and of an organisation's `config.yml`, which has the same format. How they work together, with examples: [Configuration](CONFIGURATION.md). Ready-made settings: [Policy cookbook](POLICY_COOKBOOK.md).

This page is made from the [schema](../src/emissiongate/data/config.schema.json) and the package's [defaults](../src/emissiongate/data/policy.yaml) by `scripts/config_reference.py`. An unknown key, a wrong type or a value out of range is an error, never a default. `emissiongate config validate FILE` finds them all.

## The file

| Key | Value | Default | Meaning |
|---|---|---|---|
| `version` | `1` | **must be given** | The version of this format. Always 1, and always there. |
| `gate` | [mapping](#gate) | — | How the check is decided. |
| `sweep` | [mapping](#sweep) | — | What the sweep may open as pull requests. |
| `limits` | [mapping](#limits) | — | The highest thresholds a repository may set. Only in an organisation's file. |
| `schedule_allowed_environments` | list of text | `["dev", "test", "staging"]` | Environment tags where a schedule may be suggested. Replaces the list. |
| `required_tags` | list of text | `["Environment", "Owner"]` | Tags a resource must have, or it is protected. Added to the defaults. |
| `protected_tags` | list of [mapping](#protected_tags-each) | see [the package](../src/emissiongate/data/policy.yaml) | Resources never, or only partly, touched. Added to the defaults. |
| `suppressions` | list of [mapping](#suppressions-each) | — | Added to the defaults. |
| `projects` | list of [mapping](#projects-each), at most 200 | — | The root modules of this repository. Without it, they are found. Only in a repository's own file. |

## gate

How the check is decided.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `warn_kg_co2e_yr` | number, 0 or more | `25.0` | Net change that adds a warning, kgCO2e a year. |
| `ack_kg_co2e_yr` | number, 0 or more | `100.0` | Net change that needs a human's acknowledgement, kgCO2e a year. |
| `ack_label` | text | `"eg/carbon-accepted"` | The label that, with a review, acknowledges an increase. |
| `not_evaluated_conclusion` | `"failure"` or `"neutral"` | `"failure"` | The check when a change is not evaluated. GitHub counts neutral as passing. |
| `min_coverage` | number, 0 to 1 | `0.0` | Share of the changed resources of a kind the gate can measure that must have a figure. Below it the change counts as not evaluated. |
| `assumed_utilisation_band` | 2 × number, 0 to 1 | `[0.1, 0.9]` | Lowest and highest load assumed for a resource without telemetry. |
| `assumed_gpu_utilisation` | number, 0 to 1 | `0.5` | GPU load assumed for a resource without telemetry. |
| `max_suggestions` | whole number, 0 to 20 | `3` | The most suggestions in one comment. 0: none. |
| `assumed_schedule` | 2 × text | `["0 8 * * MON-FRI", "0 20 * * MON-FRI"]` | On and off time, as weekly cron, of a suggested schedule. |
| `approval` | [mapping](#gateapproval-and-approval-of-a-rule) | `{"min_reason_chars": 10}` | Asked of every acceptance. |
| `rules` | list of [mapping](#gaterules-each), at most 50 | see [the package](../src/emissiongate/data/policy.yaml) | Stricter thresholds or approvals for a part of a pull request. |
| `break_glass` | [mapping](#gatebreak_glass) | `{"label": "eg/break-glass", "users": [], "teams": []}` | Who may let an increase through in an incident. Without it: nobody. |

## gate.approval, and approval of a rule

What an acceptance must meet, beyond write access and a review on the last commit.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `separation_of_duties` | `true` or `false` | — | Whoever accepts must not be the author of the pull request. |
| `approvers` | [mapping](#approvers-of-an-approval) | — | Who can accept. Without it: whoever has write access. |
| `min_reason_chars` | whole number, 1 to 500 | — | How long the reason must be. |
| `ticket` | text | — | A ticket the reason must name; `#` is a number, as in `OPS-#`. |

## approvers of an approval

One of these must be the person who accepts.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `users` | list of text | — | User names on GitHub or GitLab, account IDs on Azure DevOps or Bitbucket. |
| `teams` | list of text | — | Short names of teams in the repository's organisation. |

## gate.rules, each

Stricter for some environments, some directories, or both. Rules only add up.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `name` | text | **must be given** | What the comment calls it. The same name as a default rule replaces that one, but never a rule of the organisation. |
| `environments` | list of text | — | Values of the `Environment` tag, in any case. |
| `paths` | list of text | — | Directories of projects, with all below them; `.` is everything. |
| `warn_kg_co2e_yr` | number, 0 or more | — | Net change of what the rule covers that adds a warning, kgCO2e a year. |
| `ack_kg_co2e_yr` | number, 0 or more | — | Net change of what the rule covers that needs an acknowledgement. |
| `approval` | [mapping](#gateapproval-and-approval-of-a-rule) | — | Asked, besides the rest, of whoever accepts what the rule covers. |

## gate.break_glass

Who may let an increase through in an incident. Off until someone is named.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `label` | text | `"eg/break-glass"` | The label that says it is an incident. |
| `users` | list of text | — | User names on GitHub or GitLab, account IDs on Azure DevOps or Bitbucket. |
| `teams` | list of text | — | Short names of teams in the repository's organisation. |

## limits

How far a repository may raise a threshold. Without it: not above the organisation's own.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `warn_kg_co2e_yr` | number, 0 or more | — | The highest `gate.warn_kg_co2e_yr` in a repository's file. |
| `ack_kg_co2e_yr` | number, 0 or more | — | The highest `gate.ack_kg_co2e_yr` in a repository's file. |

## sweep

The pull requests that the sweep opens (docs/SWEEP.md).

| Key | Value | Default | Meaning |
|---|---|---|---|
| `pull_requests` | `true` or `false` | `false` | Whether `emissiongate deliver` may open them. A repository has to allow it in its own file, and an organisation's `false` stops it everywhere. |
| `max_open` | whole number, 0 to 100 | `3` | How many may be open at one time. The lower of two files counts. |
| `max_per_week` | whole number, 0 to 100 | `5` | How many may be opened in seven days. The lower of two files counts. |
| `quiet_hours` | list of [mapping](#sweepquiet_hours-each), at most 20 | — | When none is opened. Those of an organisation and a repository add up. |

## sweep.quiet_hours, each

A time of the week in which the sweep opens nothing.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `time_zone` | text | `"UTC"` | Whose clock, as in `Europe/Berlin`. |
| `days` | list of `"mon"` or `"tue"` or `"wed"` or `"thu"` or `"fri"` or `"sat"` or `"sun"` | `["mon", "tue", "wed", "thu", "fri", "sat", "sun"]` | The days it starts on. |
| `start` | text | **must be given** | In quotes, as in `"18:00"`. |
| `end` | text | **must be given** | Before `start`, it is on the next day. The same as `start`: a whole day. |

## protected_tags, each

Resources with this tag get no suggestion, or only some. They are still measured.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `key` | text | **must be given** | The name of the tag. |
| `values` | list of text | **must be given** | Any of these values. |
| `action` | `"refuse"` or `"restrict"` | **must be given** | `refuse`: no suggestion at all. `restrict`: only `allow_interventions`. |
| `allow_interventions` | list of `"rightsize"` or `"schedule"` or `"graviton"` or `"storage_tier"` or `"time_shift"` | — | With `restrict`: what may be suggested. |
| `forbid` | list of `"expiration"` or `"deletion"` | — | What the sweep may never propose for stored data. |

## suppressions, each

A suggestion that is not wanted, until a date.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `resource_id` | text | **must be given** | The resource's address in the code. |
| `intervention` | `"rightsize"` or `"schedule"` or `"graviton"` or `"storage_tier"` or `"time_shift"` or `"*"` | **must be given** | The kind of suggestion, or `*` for all. |
| `owner` | text | **must be given** | The person or team that answers for it. |
| `reason` | text | **must be given** | Why. |
| `until` | date | **must be given** | The last day it applies. |
| `label` | `"eg/false-positive"` or `"eg/needs-context"` or `"eg/wrong-fix"` | — | What was wrong with it, for your own overview. |
| `source_pr` | text | — | Where it was decided, for example a pull request's address. |

## projects, each

A directory that is planned on its own.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `dir` | text | **must be given** | From the top of the repository; `.` is the top. |
| `name` | text | — | What the comment calls it. Without it: the directory and workspace. |
| `workspace` | text | — | The OpenTofu workspace, for code that uses `terraform.workspace`. |
| `var_files` | list of text | — | Variable files for `-var-file`, in order, as paths from `dir`. |
