# ADR-0066: A change is compared with the commit where its branch began

- Status: accepted (2026-12-29, by the maintainer, who approved the decisions of E10 in advance)
- Date: 2026-12-29
- Builds on ADR-0023 (what is planned) and ADR-0034, which already did this for `gate --local`
- Changes no invariant. It repairs invariant 14: an increase above the threshold needs a person

## Context

In a pull request the gate compared the last commit with `pull_request.base.sha`. That is the tip of the target branch, and not where the branch began. A test on 29 December 2026 showed it: a pull request that changed only a
README, from a branch behind its target, got −57.1 kgCO2e a year. In the same way an increase that others had merged hides one of the pull request's own.

## Decision

- **The code is compared with the merge base**, as GitHub's own *Files changed* does. The list of changed files, and so the projects that need a plan, comes from there too.
- **The configuration still comes from the target as it is now.** Its rules may have become stricter, and an old branch must not keep the old ones.
- **No merge base, or more than one, is "not evaluated"** (`base_unknown`). Branches that were merged into each other can have several, and the figure would depend on which one is taken. Merging the target into the branch
  leaves exactly one.
- **One plan against real state stays as it is.** It says what applying it does, whatever the branches are.

## Consequences

- `base_sha` in the result is the commit that was compared with.
- The checkout needs its whole history. Our workflows have `fetch-depth: 0`.
- Two pull requests of +90 each pass a threshold of 100, each alone. That was so before: the gate judges a change, not the sum of all.

## Alternatives

- **Compare the target with the merged result.** It says best what merging does, but it changes with every merge of others, while an acceptance is for one commit.
- **Ask people to keep branches up to date.** It works, and nothing would tell those who do not.
