# ADR-0070: A stopped sweep can go on, and a schedule can start one

- Status: accepted (2026-12-29, by the maintainer)
- Date: 2026-12-29
- Builds on ADR-0030 (the Action), ADR-0067 (the sweep's inventory), ADR-0068 (delivery) and ADR-0069 (loads from files)
- Changes no invariant

## Context

Milestone M6 left `run --resume` out. A sweep that reaches a limit, or is killed, starts again from nothing, and plans every fix once more. And a sweep that somebody has to remember is not run often. Customers have a scheduler already: GitHub Actions.

## Decision

**Resume**

- **`run --resume RUN_ID` is a new run**, with its own id, ledger, approval and budget. It adds nothing to the old ledger, which may have been sealed.
- **It takes finished fixes, not a state.** Each fix whose plan passed is an event in the ledger, with all that is needed to draft it. Everything before that takes seconds and is computed again.
- **It takes a fix only if the same work would be done again.** The event has a hash of the program's version, factors, policy, suppressions, mode, models, OpenTofu with its providers, code, resource and candidate, loads included. If one of them has changed, the fix is planned anew.
- **The old ledger must be intact**, and the run unfinished. The new ledger names the run, the event and the head of the ledger that a fix came from.
- **A run that took fixes has no payback ratio.** The energy they cost is in the other run's figure.

**On a schedule**

- **The Action gets three commands.** `queries` and `sweep` run without a network and refuse a token. `deliver` holds the token and, like `publish`, reaches only GitHub's API, which is checked before the token is used.
- **Two jobs.** The first has a cloud role that only reads, and no right to write in GitHub. Any workflow on that branch that may ask GitHub for a token can use the role too. The second can write in GitHub, has no cloud role and never sees the plan. It runs in an environment with required reviewers.
- **The customer's job makes the plan and asks CloudWatch**, as in ADR-0019 and ADR-0069. No container of the Action gets their credentials.
- **The scheduled run approves its own budget**, which is in the policy. Its manifest says that a workflow approved it, and who started that. What is opened is approved by a person, in the environment, who can read the drafts first.
- **We ship an example of the role.** It can read one state file and metrics, and nothing else. A test reads the list of its actions.

## Consequences

- A stopped run in GitHub Actions starts again from nothing: its runner is gone. `--resume` is for a run on a machine that stays.
- A plan with `-refresh=false` shows the state as the last apply left it. What somebody changed by hand is not seen. With a refresh, the role needs to read every resource.
- The artefact of `sweep` has the names of resources and the text of the fixes, as that of `publish` has. It never has the plan or the metrics.
- GitHub switches off a schedule after 60 days without activity, in public repositories.

## Alternatives

- **Go on from the last checkpoint in the same ledger.** It saves some seconds. But one run would have two budgets and two approvals, and its evidence would have to be made twice.
- **A scheduler of our own.** That is a service, which ADR-0009 excludes.
- **One job for all.** Then the job that runs OpenTofu and has the cloud role could also write to the repository.
