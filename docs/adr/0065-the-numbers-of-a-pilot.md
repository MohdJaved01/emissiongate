# ADR-0065: The numbers of a pilot come from the evidence, without names

- Status: accepted (2026-12-29, by the maintainer, who approved the decisions of E10 in advance)
- Date: 2026-12-29
- Builds on ADR-0052 (evidence of a run) and ADR-0054 (names in evidence)
- Changes no invariant

## Context

A pilot has to say how often the gate asked, whether people followed a suggestion, and how much was proposed and how much was merged. The evidence of each run has nearly all of it. An organisation will send
such numbers to others, us included, only if they hold nothing that it keeps to itself.

## Decision

- **`emissiongate evidence summary RUNS…`** adds up the evidence of many runs. It verifies each run first and stops at the first that was changed.
- **The result has numbers only**: no names of people, repositories, resources or files, and no reasons.
- **Proposed and merged are apart.** Merged needs a list of merged pull requests with their last commit (`--merged`), which the user fetches. The command has no network. A pull request counts as merged only if the
  run is of that last commit.
- **For each pull request the last result counts** as proposed, and the result of the merged commit as merged. Two things look at all of its runs: whether it ever needed an acknowledgement or break-glass, and which
  suggestions it ever got, the best for each resource.
- **A suggestion counts as followed** if a later run of the same pull request has what it proposed. That shows that it was done, and not why.
- **A run that is not complete is an error**, not left out in silence.
- **It refuses to mix** synthetic and customer data, and with `--merged` runs of several repositories, because pull request numbers are not unique then.

## Consequences

- The figures are those of the runs, computed again from nothing. Rounding is for the page only.
- The install time and the number of wrong results are not in the evidence. The [pilot guide](../PILOT.md) says how to count them by hand.
- Runs whose artefact has expired are missing, and the summary cannot know that.

## Alternatives

- **Send metrics to us.** Invariant 12 rules it out.
- **Ask GitHub from the command which pull requests were merged.** That needs a token in a command that otherwise needs none.
