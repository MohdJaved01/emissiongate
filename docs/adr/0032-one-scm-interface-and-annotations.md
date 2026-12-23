# ADR-0032: One SCM interface, GitHub Enterprise, and annotations on changed lines

- Status: accepted (2026-12-23, under the maintainer's standing approval for E2)
- Date: 2026-12-23
- Builds on ADR-0011 (GitHub over httpx), ADR-0022 (fail closed) and ADR-0030 (the Action)
- Changes no invariant

## Context

The gate talked to github.com only, with the address as a constant and GitHub's JSON read in the
orchestrator. It read at most ten pages of any list, so on a very busy pull request it could miss the
label event that an acknowledgement depends on, or a changed workflow file. The check said how much carbon,
but not where in the change it comes from.

## Decision

- **`tools/scm/` holds what the gate needs from any platform**: read a pull request, its files, labels,
  reviews and permissions; write one comment and one check. The orchestrator sees only these types.
  GitHub is the first adapter. GitLab and others are E12.
- **An adapter answers completely or raises.** Lists are read to their end. GitHub lists at most 3,000 files
  of a pull request without saying that it stopped, so 3,000 is an error, and the check fails closed.
- **The API's address comes from `GITHUB_API_URL`**, which the runner sets: github.com, `api.NAME.ghe.com`
  or a server's `/api/v3`. There is no setting of our own, because the token goes to this address and a
  file in a checkout must not be able to change it. For the same reason a `.env` file now sets only
  `EG_*` names. The address must be https, with nothing else in it.
- **Annotations.** Each resource is shown on the first line the pull request adds to its block, or to its
  launch template's or schedule's block. `evaluate` finds the block from the plan's own
  configuration: the directory that was planned, and the local path of each module. `publish` uses such a location
  only if the platform's own diff says that line is added, so a forged evaluation cannot point elsewhere.
  At most 50, the largest changes first. The text carries the range of an assumed figure and its
  provenance, like the comment.
- **`report: both | comment | check-run`** chooses what is written. Only the check can be required. With
  `comment`, a refusal replaces the comment, so an older "pass" does not stay.

## Consequences

- A resource has no annotation when it is removed, when its value is set in another place (a variable, a
  module's input), when its module is not in the repository, when a file in its directory is in JSON or
  does not parse, or when a plan made elsewhere fits more than one directory. It is in the comment, which
  lists up to 40 rows, and in the evidence, which has them all.
- **GitHub Enterprise Server is not tested.** The address, the certificate authority and the restricted
  network are covered by tests against mocks, and no server was available. GitHub's artefact actions do not
  support a server from version 4 on, so there the Action leaves artefacts to the workflow
  ([USING_THE_GATE.md](../USING_THE_GATE.md)).
- `evaluation.json` gained `sources`. Evaluate and publish must be the same version, as before.
