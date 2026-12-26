# ADR-0047: An organisation's policy can only get stricter, and a policy can be tested

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Changes ADR-0033: a repository could raise a threshold that its organisation set. Builds on ADR-0019 (trusted inputs), ADR-0039
- Changes no invariant

## Context

An organisation could set a threshold, and any repository could set a higher one. There was one threshold for a whole pull request, so
production and a sandbox had the same. `policy.yaml` had no schema: a misspelt key in it was not seen. And nobody could try a policy
before it was in force.

## Decision

- **What an organisation's file sets is the limit.** A repository's file can lower a threshold, ask for more coverage, assume a higher
  GPU load and add rules. It cannot do the opposite. `limits` in the organisation's file leaves room where the organisation wants it.
- **Going past a limit is an error, not a quiet correction**, as for every other mistake in a configuration (ADR-0033).
- **A repository's list of projects hides nothing from its organisation.** Changed code that no listed project uses is a note (ADR-0039). With an
  organisation's file in force it makes the pull request "not evaluated".
- **Rules for a part of a pull request.** `gate.rules` names environments (the `Environment` tag), directories of projects, or both. A rule can
  have its own thresholds and ask more of whoever accepts (ADR-0048). The net change of what a rule covers is compared with the rule's
  threshold, besides the comparison of the whole. So rules only add up, and no order between them has to be explained.
- **What cannot be placed counts everywhere.** A resource without a readable `Environment` tag, or in a plan that does not say its directory,
  is covered by every rule. What it saves is not set against the increase of the others, since it may not belong with them.
- **A rule with the name of one of the package's rules replaces it**, but not below an organisation's file.
- **One strict schema per file.** `policy.yaml`, `suppressions.yaml` and `config.yml` refuse an unknown key, a wrong type and a missing guardrail.
  The JSON Schemas are generated from the code.
- **`emissiongate policy test`** runs made-up changes through a policy, with the code the gate runs. `examples/policies/` has three reference
  policies with their cases, which this repository's CI runs.

## Not chosen

- *Rego or another policy language.* The gate decides four things. A second language would have to be learned, sandboxed and versioned.
- *Thresholds per directory that are higher than the repository's.* Set the repository's threshold high, and add a rule for what must be lower.

## Consequences

- A threshold that the organisation's file does not set stays the repository's own choice.
- An organisation that relied on repositories raising its thresholds must add `limits`.
- A copy of the whole `policy.yaml` of an earlier version is refused if it has `gate.watch_paths`, which never did anything.
- A pull request without `Environment` tags is treated as production where a rule says so. That is one more reason to tag.
- The `Environment` tag is written by the author of the change. Someone who tags a production resource `dev` gets the rules for `dev`; a rule for
  a directory does not depend on the tag.
