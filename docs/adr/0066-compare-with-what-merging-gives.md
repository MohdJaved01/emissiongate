# ADR-0066: The target branch is compared with what merging gives

- Status: accepted (2026-12-29, by the maintainer, who approved the decisions of E10 in advance)
- Date: 2026-12-29
- Builds on ADR-0023 (what is planned), ADR-0031 (plans made elsewhere) and ADR-0034 (`gate --local`)
- Changes no invariant. It repairs invariant 14: an increase above the threshold needs a person

## Context

In a pull request the gate compared the tip of the target branch with the last commit of the pull request. If the branch is behind its target, what others merged since counts as undone. A test on 29 December 2026 showed it: a pull request that
changed only a README got −57.1 kgCO2e a year. In the same way an increase that others had merged hides one of the pull request's own, and the check passes.

The first repair was to compare from the commit where the branch began. A security review found the way around it: start from an old commit, copy a decrease that others have merged since, and add an increase. From where the
branch began, the two cancel out. Merging adds only the increase.

## Decision

- **The gate plans the tip of the target, and the result of merging the pull request into it.** That is what a merge does, whatever the history of the branch is. If the branch already has everything of the target, the result is its last commit.
- **The tip comes from the checkout, not from the event.** `pull_request.base.sha` can be an old commit: on 29 December 2026 our demo pull request still named one from October. With such a base the copied decrease works
  again. `fetch-depth: 0` brings every branch as it is, and the Action takes `refs/remotes/origin/<target>`. It refuses a checkout of a fork, which has the fork's branch of that name. An input `base-sha` still wins.
- **Git merges, into a directory of the run** (`git merge-tree`). The repository is only read, and no commit is made. The pull request's `.gitattributes` is not used, because it could settle a conflict in a way that GitHub does not.
- **What cannot be merged is "not evaluated"** (`not_mergeable`): conflicts, unrelated branches, or a checkout without the whole history.
- **With given plans** the plans say what they say, so they must be of the merged code. Our workflows check that they planned the merge of the right commit into the target as it is now: a re-run gets the old merge commit from GitHub. The gate refuses what cannot be merged there too, and if the configuration
  lists projects, the same comparison tells which of them need a plan. Only without such a list, a checkout with a part of the history gets a note instead.
- **`gate --local` still starts where the branch began.** It informs one person, and passes or fails nothing for others.

## Consequences

- `base_sha` in the result is the tip of the target, and `head_sha` the last commit of the pull request, as before. The merged tree is in the ledger.
- An annotation is left out if merging changes its file, because the line may be another one in the pull request.
- A suggestion for a file that others changed since comes with a note to update the branch first.
- The checkout needs its whole history. Our workflows have `fetch-depth: 0`. It needs git 2.41 or later; the image has it.
- The result is for the target as it was at that moment. If others merge afterwards, the figure can change, and no new run starts by itself. *Require branches to be up to date before merging* closes that.
- **Rebase and merge** replays the commits one by one, and can end in something else than a merge: for example if the branch makes a change that the target has, and undoes it again. The same setting closes that too.
- Two pull requests of +90 each pass a threshold of 100, each alone. That was so before.

## Alternatives

- **Compare from where the branch began.** See above: it hides an increase behind a copied decrease.
- **Take GitHub's own merge commit** (`refs/pull/N/merge`). It is the same result, but the gate would need it in the checkout, and would work on one platform only. Our example for given plans uses it, because its plans are made in a GitHub job anyway.
- **Only ask people to keep branches up to date.** Nothing would tell those who do not.
