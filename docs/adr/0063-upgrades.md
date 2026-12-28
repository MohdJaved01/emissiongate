# ADR-0063: The version before stays readable

- Status: accepted (2026-12-28, by the maintainer, who approved the decisions of E9 in advance)
- Date: 2026-12-28
- Builds on ADR-0021 (compatibility) and ADR-0033 (the configuration is strict)
- Changes no invariant

## Context

ADR-0021 says that a removal comes after a minor version that warns. Nothing could warn: an unknown key is an error, and so was a renamed one. And nothing checked that a new version still reads what the
one before wrote.

## Decision

- **A table of renamed keys** (`RENAMED` in `core/consumer.py`). An old name is read as the new one, as strictly, and the comment and `config validate` say what to change and until which version. Both
  names in one file are an error. The table is empty today.
- **`tests/compat/<version>/`** has files made with a released version: a run with its evaluate step, and configuration files with every key. A test verifies, exports and replays them, and publishes the
  evaluation. They are never made again.
- **The previous minor version is supported in this sense**, for as long as the methodology and factors are the same as far as replaying goes. Each new minor version adds its folder when it is
  released, and the one before the previous may go.
- **`version: 1` of the file changes only if a rename is not enough.** Then a converter comes with it.

## Consequences

- An older version still refuses newer files. A strict reader cannot do otherwise, and [the runbook](../RUNBOOKS.md#take-back-a-version) says so.
- A field that is added to a stored result needs a default, or the test fails.

## Alternatives

- **Ignore unknown keys.** Then a misspelt threshold leaves a weaker one in force, which ADR-0033 ruled out.
