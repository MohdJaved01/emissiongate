# ADR-0041: The methodology has a version and a written scope

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0021 (compatibility)
- Changes no invariant

## Context

A comment named the factors it used, but not the rules. Two releases can give different figures for the same change with
the same factors, as 0.2.0 and 0.3.0 do. What the figures leave out was spread over several sections of `METHODOLOGY.md`, and a
reader of a comment could take them for a whole footprint.

## Decision

- **`METHODOLOGY.md` has a version**, 1.1 now, and a table of what each version changed. `core/methodology.py` has the same number and a
  test holds the two together. It changes when the same input can give another figure or range.
- **It is in every comment, check, prediction, run manifest and ledger event of figures.**
- **Publish refuses an evaluation made with another version.** It would explain figures with rules that did not make them. Both
  steps already have to be the same version of the gate, so this only affects a mistake.
- **§0 says what is in scope:** location-based emissions of the electricity used, which is Scope 2 for AWS and part of Scope 3,
  category 1 for the customer. Not in scope: embodied emissions, network, fuel supply, market-based figures. Every
  comment says so in one sentence.
- **Embodied emissions stay out.** CCF has figures for them. Nobody has reviewed them for this use, and adding them would change every
  result. If the methodology review asks for them, they come as an option with a label of their own.
- **Market-based figures stay out** until a customer brings the contracts they need.

## Consequences

- A change of the rules now shows as a changed version, not only in the changelog.
- 1.0 is the name for the rules of release 0.3.0, which did not state one.
- Someone who needs a total for a report is sent to the provider's own figures (§4).
