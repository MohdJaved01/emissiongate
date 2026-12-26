# ADR-0050: A policy can ask for coverage, and a suppression ends

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0022 and ADR-0033
- Changes no invariant

## Context

A pull request with ten new databases and a figure for one of them passed, with the other nine in a list. And a suppression could last for good, with nobody
to ask about it.

## Decision

- **`gate.min_coverage`** is the share of the changed resources of a kind the gate can measure that must have a figure. Below it the pull request is
  "not evaluated" and says so; the figures there are, are still shown. Every other type is not counted: those whose
  energy follows their use, and those the gate cannot read yet, such as `aws_emr_cluster`. The comment lists them as not assessed. The package asks for nothing (0), because what an organisation can reach depends on what it runs.
- An increase that is above a threshold still needs an acceptance, and an acceptance does not make up for missing coverage.
- **The plan's `on_error` key is not added.** `gate.not_evaluated_conclusion` is that key, and its default stays `failure`: ADR-0022 decided this after the
  plan was written.
- **A suppression needs an owner, a reason and a last day.** When it has ended, the suggestion comes back, and the comment says that it has ended and whom to ask.
  `config validate` and `policy validate` list what has ended.

## Consequences

- An existing suppression without an owner, a reason or a last day is refused, and the message names the key.
- `sync-feedback`, which would propose suppressions, comes with live pull requests (E11). It will do so by pull request.
