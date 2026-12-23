# ADR-0033: A strict configuration file that says only what differs

- Status: accepted (2026-12-23, under the maintainer's standing approval for E2)
- Date: 2026-12-23
- Builds on ADR-0019 (trusted inputs), ADR-0022 (fail closed) and ADR-0026 (defaults in the package)
- Changes no invariant

## Context

To change one threshold, a repository had to commit a copy of the whole `policy.yaml`. The copy did not follow
later versions, a misspelt key was ignored and left the default in force, and an organisation with fifty
repositories had fifty copies.

## Decision

- **`.emissiongate/config.yml` states only the differences** and must say `version: 1`. It holds what the gate
  and its guardrails use: thresholds, assumed load, environments, tags and suppressions. Budgets, models and the
  sweep's detection thresholds are not in it.
- **An organisation's file has the same format.** The workflow checks it out and gives the directory
  (`org-config`, or `EG_ORG_CONFIG`). The gate fetches nothing itself, so evaluate stays without network
  and a token for another repository never reaches the engine.
- **Order: package, organisation, repository.** `gate` keys and the environment list replace; required tags,
  protected tags and suppressions only add. So no file can take away a protected or required tag that
  ships with the engine. The environment list can grow: it only decides where the gate *suggests* a
  schedule, and a person commits the suggestion or not.
- **The gate's suggestions obey the same guardrails as the sweep.** Until now only the sweep read protected
  tags, required tags and suppressions, so in the gate these keys would have done nothing. A protected
  resource is still measured. A suppression may name a resource by its address.
- **Trusted sources only.** The repository's file is read from the base commit (evaluate) and from the default
  branch (publish), never from the pull request's tree. An organisation's file inside the pull request's checkout
  is refused.
- **Anything unclear is an error**: an unknown or repeated key, a wrong type (`"100"` is not a number), an empty
  value, a number that is not plain decimal (YAML reads `0250` as 168), an alias, a symlink, a file over
  256 KiB, a file named `config.yaml`, a warning threshold above the
  acknowledgement threshold, or an assumed load outside its own range. Evaluate exits with code 2 and publish sets a failing
  check that says why. The pydantic models are the rule; the JSON Schema is generated from them, and a
  test compares the two.
- **Whole-file replacement stays, but is not mixed.** `.emissiongate/policy.yaml` and `suppressions.yaml`
  work as before. With a `config.yml` or an organisation's file beside them there is no clear order, so
  the gate refuses.

## Consequences

- The ledger and the evidence name every source: the commit, or the SHA-256 of the organisation's file.
- A resource without an `Environment` or `Owner` tag no longer gets a suggestion in the gate. The comment
  names the reason. One protected instance of a `for_each` protects the block they share.
- `rightsize` and `graviton` edit the launch template. When anything else in the code uses the same
  template, they are no longer suggested: that may be protected, and its carbon was not counted.
- A broken file on the default branch fails every pull request until it is fixed. The pull request that breaks it is itself
  checked with the old file, so run `emissiongate config validate` in it.
- **A repository can raise a threshold its organisation set.** Bounds, "only stricter" and per-path settings are
  E5, and so is a schema for `policy.yaml` itself.
- The two halves must be given the same organisation file. If they are not, publish's thresholds decide the
  check, on figures made with evaluate's assumed loads. The comment states the loads that were used, and says
  when the configuration on the default branch now has others.
