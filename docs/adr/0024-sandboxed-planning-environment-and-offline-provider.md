# ADR-0024: Sandboxed planning: an allowlisted environment and a gate-generated offline provider

- Status: accepted (2026-12-22, by the maintainer)
- Date: 2026-12-22
- Amends: ADR-0023, on what a root `provider "aws"` block must contain
- Changes no invariant. It implements invariants 10, 13 and 15 for the plans the gate runs.

## Context

In sandbox mode the gate plans the pull request's configuration itself (ADR-0018). Before this change:

- **Environment.** tofu inherited the runner's environment minus a denylist of secret-looking names.
  A denylist misses what it does not name, such as `TF_CLI_ARGS`, `TF_VAR_*`, a CLI config file with
  registry credentials or a network mirror, proxies, `~/.aws`, and a plugin cache.
- **Provider configuration.** The PR's own provider blocks decided whether the AWS provider stayed
  offline, so ADR-0023 required every `provider "aws"` block to carry dummy keys and three `skip_*`
  flags. Real configurations do not, so almost none could be planned.

E1 asks for OpenTofu to run with an environment allowlist, read-only inputs, working and data
directories outside the checkout, no network, as an unprivileged user, and with "a provider
configuration that EmissionGate generates for offline use".

## Decision

- **Environment allowlist** (`tools/tf._env`). tofu inherits only `PATH`, the locale and timezone,
  and the variables Windows needs to start a process. Home, temp and XDG directories point at an
  empty directory created per workspace outside the configuration. `TF_CLI_CONFIG_FILE` points at an
  empty file there. As defence in depth, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are set to
  dummy values and `AWS_EC2_METADATA_DISABLED=true`, so any provider configuration the override
  misses still finds no real credentials and never asks the instance metadata service.
  Everything else is dropped. This applies to every tofu run, the sweep's included.
- **Read-only inputs.** In sandbox mode (the gate), the workspace copy's files are read-only.
  Directories stay writable for tofu's own lock file and `plan.bin`. The data directory is per run,
  outside the checkout.
- **A generated override.** After the screen passes, the gate writes
  `emissiongate_offline_override.tf` into the root of each planned copy (`core/safety.offline_override`).
  - **What it sets.** It sets dummy keys and the `skip_*` flags on the default `provider "aws"` and on
    each alias declared in a root file OpenTofu loads. It never sets a region, because the carbon
    figure depends on the region, so it stays the PR's.
  - **Where it goes.** It is written into the tofu workspace, not the exported tree, so nothing that
    reads the PR's files sees it.
  - **The name is reserved.** A PR path with that name as any component, in any of the four formats
    and in any case, is refused. If writing the override fails, the PR is a recorded "not
    evaluated". The ledger keeps the override's SHA-256.
- **What the screen still requires** (amending ADR-0023):
  - **Root provider blocks.** They may leave out the dummy keys and `skip_*` flags. When present,
    the flags must be literally `true` and the keys non-empty plain strings. Override files merge
    in name order, so this rule stops any file from undoing the generated settings.
  - **Root `configuration_aliases`.** These are refused. An alias declared only there has no
    provider block, so the override cannot reach it.
  - **Aliases.** An alias must be a plain identifier. That is OpenTofu's own rule, and it makes the
    alias safe to write into the override.
  - **Provider blocks outside the root.** The override does not reach them, so they must still
    carry the offline settings.
  - **A default provider.** The root must still declare a default `provider "aws"`. The gate does
    not generate one, because it would have to invent a region.
- **No network and an unprivileged user.** These are not done in the engine. They come from the
  runner, through the reference workflow's egress restriction and, in E2, a container that runs as
  a non-root user with no network. Namespaces created from inside the job are not portable across
  runners.

## Consequences

- A PR whose provider block is written for real AWS, with just a `region` and aliases, now plans
  offline. CI checks this end to end, with no credentials anywhere in tofu's environment
  (`test_provider_written_for_real_aws_plans_offline`).
- The runner's environment can no longer change a plan. A tool that needs a variable passed to tofu
  must be added to the allowlist on purpose.
- Configurations with backends, data sources or other providers are still refused, as before. Lifting
  that needs more generated overrides (a local backend), each verified against tofu, or plan-JSON
  mode (E2).
- "No network, unprivileged user" stays open in E1 until the reference workflow restricts egress.
