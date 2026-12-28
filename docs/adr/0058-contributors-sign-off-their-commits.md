# ADR-0058: Contributors sign off their commits

- Status: accepted (2026-12-28, by the maintainer, who approved the decisions of E8 in advance)
- Date: 2026-12-28
- Builds on ADR-0018 (Apache-2.0, one maintainer) and ADR-0057 (required checks)
- Changes no invariant

## Context

Section 5 of the Apache License puts a contribution under the licence. It does not make the contributor say that they had the right to give it, and
an organisation that adopts EmissionGate asks exactly that. There are two usual answers: a sign-off on each commit (the Developer Certificate of
Origin, DCO), or a contributor licence agreement (CLA) that somebody signs and somebody keeps.

## Decision

- **DCO, no CLA.** Each commit has `Signed-off-by:` with its author's address. A CLA is worth its trouble only for a company that wants to sell
  the code under another licence as well. Nobody plans that. A later company would have to ask the contributors.
- **The check `sign-off` is required** on every pull request, by the ruleset in `.github/rulesets/main.json` once GitHub has it (ADR-0057). Our own script does it (`scripts/check_sign_off.py`), not an app that would need rights in the repository.
- **The owner's and Dependabot's own commits need none**: the owner has nobody to certify it to, and Dependabot changes version numbers. That holds only in a pull request
  that the same account opened. Who wrote a commit is taken from an address that anybody can type; who opened a pull request is not. So a commit
  that GitHub knows as another account's fails as well, unless the owner opened the pull request.
- **Merge commits count.** A merge can hold any change. Contributors rebase instead of merging `main` into their branch.
- **The script comes from `main`**, not from the pull request.
- **A program does not sign off.** Only a person can certify something; the Linux kernel has the same rule. A person who hands in
  what a tool wrote signs it off as their own, and the commit names the tool. Commits by a bot account fail the check.

## Consequences

- Somebody's first pull request can fail because of a missing line. The check says how to add it.
- The check reads what a contributor wrote. It cannot know whether it is true, whether a tool added the line, or whose an address is that belongs to no account on GitHub.
- A pull request can change the workflow itself and pass, like every check here. The reviewer sees that change.
- Commits up to now have no sign-off. All were made by the owner, or by Dependabot.

## Alternatives

- **GitHub's setting "require sign-off on web commits"** covers only commits made on the web site.
- **The DCO app** does the same check, but needs to be installed with write access to checks, by a third party.
