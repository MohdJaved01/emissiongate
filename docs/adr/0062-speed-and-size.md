# ADR-0062: How long a check may take, and how large a plan may be

- Status: accepted (2026-12-28, by the maintainer, who approved the decisions of E9 in advance)
- Date: 2026-12-28
- Builds on ADR-0021 (the target of 60 seconds), ADR-0031 (plan files), ADR-0036 (projects) and ADR-0040 (suggestions)
- Changes no invariant

## Context

A required check that is slow holds up everybody, and one that runs out of memory looks like an outage. Measured on 28 December:

- Reading a plan took time that grew with the square of its size: 13 seconds for 1,200 resources that refer to each other.
- Projects were planned one after the other. Each plan takes 4 to 5 seconds, nearly all of it in the provider.
- Each suggestion costs another plan, and each project tried its own. So a pull request with many projects could plan for minutes and then show three suggestions, not
  always the three that save most.
- A plan of 10,000 resources has 40 to 80 MB. The limit was 64 MiB. The evaluation of 10,000 changed resources has more than the 2 MB that publish read.

## Decision

- **Budgets.** On the reference repository each check takes less than 60 seconds. A plan with 10,000 resources is read, judged and published in 60 seconds, with at most
  1.5 GiB of memory for each step. Tests hold both (`tests/ground_truth/test_gate_scenarios.py`, `tests/load/`).
- **The plan reader looks things up** instead of searching the whole plan for each resource. Its results are the same: compared on 158 plans of the corpus and the fuzz tests.
- **Limits.** A plan file may have 256 MiB, an evaluation 32 MiB. Both are still read whole and refused above that. An evaluation with
  more than two million values is refused too, because small values need far more memory than bytes. The publish container has at most 3 GB.
- **A plan whose references multiply is refused.** A plan does not say what `count.index` is, so with 1,700 new groups and 1,700 new templates each group can mean
  each template. The reader counts what references lead to and stops at three million.
- **In CI up to four projects are planned at the same time**, and never more than there are processors. Only OpenTofu runs in parallel. The ledger, the figures and
  the comment are made in the order of the projects, so a result does not depend on which plan ends first. Each parallel plan has its own data directory. `gate --local`
  plans one after the other, because it keeps the installed provider in one directory.
- **Suggestions are tried from the largest saving down, over all projects**, until there are as many as the comment shows (`gate.max_suggestions`). At most 12 are tried. What
  a suggestion must pass has not changed (ADR-0040).

## Consequences

- A pull request that changes many projects can now show other suggestions than before: those that save most.
- If the 12 best suggestions all fail their plan, there is none, although a 13th might have passed. The ledger has each failure.
- The memory for a parallel plan is OpenTofu's and the provider's, about 1 GB each. On a small runner of your own, fewer processors mean fewer plans at a time.
- The budget of 60 seconds is for a pull request that changes one project. Four projects take about as long on four processors.

## Alternatives

- **A streaming reader for plans.** It would need less memory, but references go in both directions, so most of the plan is needed anyway.
- **A setting for the number of plans at a time.** Nobody has asked for one. The number of processors is the better guess.
