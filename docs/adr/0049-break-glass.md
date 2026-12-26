# ADR-0049: Break-glass, for the people a policy names

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0048 and ADR-0022
- Changes no invariant

## Context

With rules about who may accept, an incident at night can be stuck on an increase that nobody else is there to accept.

## Decision

- `gate.break_glass` names users or teams, and a label (`eg/break-glass`). **It is off until someone is named.**
- One of them adds the label and submits a review with a reason, in the same way as an acceptance: on the last commit, with write access. The rules of
  ADR-0048 do not apply, except the length of the reason. They may be the author.
- **It covers an increase, and nothing else.** A change that was not evaluated, or a result that cannot be trusted, still fails (ADR-0022).
- **It never looks like a normal acceptance.** The comment, the check's title, the ledger (`gate: break-glass`) and the result
  (`accepted_how: break_glass`) say what it was.
- Below an organisation's file only the organisation can name people.

## Consequences

- For a check that fails for another reason during an incident, an administrator can still bypass branch protection. GitHub records that.
- The evidence export (E6) lists every use. Until then the ledger has it.
