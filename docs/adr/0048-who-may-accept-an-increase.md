# ADR-0048: Who may accept an increase

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on invariant 14, which leaves approval rules to policy, ADR-0022 and THREAT_MODEL B4
- Changes no invariant

## Context

Anyone with write access could accept an increase, also of their own pull request, with one word as the reason.

## Decision

An acceptance still needs the label and a review with a reason, on the last commit, by one person with write access. A policy can ask for more, always
(`gate.approval`) or for what a rule covers (ADR-0047):

- **`separation_of_duties`**: whoever accepts did not open the pull request. **The package asks for this in production** (`prod`, `production`, `prd`,
  `live`, and resources whose environment is not known).
- **`approvers`**: one of the named users, or a member of one of the named teams.
- **`min_reason_chars`**: 10 in the package.
- **`ticket`**: a form such as `OPS-#`, where `#` is a number. It is not a regular expression, which could be written so that it never ends.

All rules that cover a resource that grows apply together. One that covers only resources that shrink asks nothing.

An acceptance that is not enough is recorded with the reason, and the comment and the check say what is missing. If the platform does not answer, nobody
has accepted.

**Teams need a token of their own.** `github.token` cannot read team members. The publish step takes `members-token`, used for that one question.
Without it GitHub refuses the question, and nobody counts as a member.

## Not chosen

- *CODEOWNERS as the list of approvers.* GitHub can require a review by code owners itself. Reading the file again here would be a second, slightly
  different answer to the same question. A rule for a directory with `approvers` covers the case.
- *More than one acceptance.* Branch protection counts approvals.

## Consequences

- **A maintainer who works alone cannot accept an increase in production until they replace the package's rule** (`examples/policies/one-person`).
- Separation of duties looks at who opened the pull request. Someone who pushes to another person's branch and then accepts is not caught; GitHub's
  *require approval of the most recent push* is.
