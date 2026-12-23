# ADR-0031: The gate reads plans the customer already makes

- Status: accepted
- Date: 2026-12-23
- Builds on ADR-0018 (plan-JSON is the default for real repositories), ADR-0021 (Terraform's plan JSON is
  input; its CLI is never run) and ADR-0022 (what cannot be read is not evaluated)
- Changes no invariant

## Context

Sandbox mode plans a pull request offline, from an empty state. That is safe for anyone's code, but it
refuses what real repositories use: remote modules, data sources, other providers. Those repositories
already have a job that plans with real state and credentials.

## Decision

The gate can read that job's plan instead of making its own.

- **`gate --plan-json FILE`** reads one plan made against real state. Before and after come from
  `resource_changes`.
- **`gate --base-plan FILE --head-plan FILE`** compares the states two plans end in, from
  `planned_values`. Use it when the figure must be the pull request's alone.
- **One reader for all modes** (`core/planjson.py`, pure). The sandbox's own plans go through it too, so all
  modes follow the same rules. A plan against real state knows more, so it can quantify a resource that a plan
  from an empty state cannot.
- **Strict about the file.** One JSON object in UTF-8, at most 64 MiB, no repeated keys, `format_version`
  1.x. It refuses a plan that errored or says it is incomplete, a state file, and
  any change whose action it does not know. Terraform 1.8 and later say so for `-target` and deferred changes.
  OpenTofu's format has no such field, so its `-target` plans cannot be recognised. A refused plan is "not evaluated".
- **What the plan does not say is not known.** The resource is then listed as "not quantified", with the
  reason. Examples: an instance type known only after apply; a group pinned to an older version of its launch
  template; a schedule that is not one weekly on time and one off time; a Multi-AZ database,
  whose standby is not modelled yet.
- **Nothing is dropped.** A change to a supported resource that moves no figure, such as a disk size, is
  listed as "not assessed".
- **Region** comes from the instance itself (its attribute or ARN), then its provider's constant region,
  then the one region the provider's other resources are in, then the zone. A provider region written as a
  variable is not used: the plan shows `var.x` and a condition on `var.x` in the same way. If a region is
  still unknown, the comment says that a move would not show. AWS provider 6 states the region of every resource.
- **A resource the plan only forgets keeps running,** so it is not a saving.
- **No suggestions.** A suggestion needs a plan of the suggested change (invariant 7), and this mode runs no
  tool that could make one. The comment says so.
- **A plan holds secrets in plain text.** The ledger gets its hash, size and versions. Messages never quote it.
  Values marked sensitive are not used, not even for a figure.
- **In CI the file must be outside any checkout** (invariant 15), or a pull request could commit its own.

## Consequences

- The customer's plan job is trusted. If it plans untrusted code with real credentials, that is a risk it
  already had. The gate adds none: it runs neither the code nor a plan.
- One plan against real state measures what applying would do. That includes changes merged but not yet
  applied, and drift. The comment says so, and counts the changed resources that had drifted.
- Because nothing from the pull request runs, one job may read the plan and hold the GitHub token
  (`gate --ci --post`). On GitHub, the two-step Action is still the reference: it sets the check run.
- Sandbox mode changes too, since the reader is shared. Resources inside local modules were not listed before,
  `for_each` instances of different sizes were counted as the first one, and a group made with `count` was
  counted once. All three are now right, so such a pull request can get a different result than before.
- Under a schedule, a group's size is now the scheduled one, not `desired_capacity`: in real state that is
  only the size when the plan ran, which is 0 at night. Without a schedule it is `desired_capacity` within the
  minimum and maximum, because AWS moves it when a new bound passes it.
- Hours under a schedule are now worked out over a whole week, from both recurrences. The old formula took the
  days from the on time only: on Monday 08:00, off Friday 20:00 counted as 12 hours a week instead of 108.
  Monthly schedules, an on time without an off time, a schedule that ends, and a size outside its bounds are
  "not quantified". No golden value moves.
- In sandbox mode, changing the type in a launch template no longer counts for a group on version 1 or on the
  default version, because AWS would not give it the new version.
- Types without factors or support are listed as "not assessed". The comment used to say "not
  carbon-relevant", which is wrong for, say, an EKS node group. Support for more types is E3, and more
  instance types E4: today's 18 cover little of a real estate.
