# ADR-0073: Azure DevOps and Bitbucket, where only named people accept

- Status: accepted (2026-12-29, by the maintainer)
- Date: 2026-12-29
- Builds on ADR-0072 (the gate as one job) and ADR-0048 (who may accept)
- Changes invariant 14 for these two platforms, and extends the exception in invariant 13 to Bitbucket

## Context

An acceptance needs a label, a reason and a person who may push. Azure DevOps does not say who added a label. Bitbucket has no labels on pull requests.

Neither lets us ask whether *another* person may push, with a token that a pipeline should have:

- Azure DevOps answers that question for the caller only. Its report on everybody's rights needs the right to manage security (`vso.security_manage`).
- Bitbucket says that access tokens cannot ask for rights at all.

There is a second problem. A plan holds secrets. In both systems, what one job leaves for the next can be downloaded by others, and the documentation names no way to stop that.

## Decision

- **Only people whom the policy names may accept**: `gate.approval.approvers.users`, in the target branch's configuration or the organisation's. If it names nobody, nobody can accept. Teams do not count here. Someone has to be named in every rule that applies.
- **They are named by the ID of the account**, a UUID. A display name can be changed by its owner. If somebody else tries, the gate's comment shows their ID, which is also how to find one's own.
- **One comment has everything**: the label's text, the commit, the reason. **The commit in full**: somebody can make another one with the same first 8 characters within minutes, and it would inherit the acceptance. This now holds for GitLab as well. A comment that was changed later does not count.
- **Nobody can get in the way.** If several people wrote such a comment, one that meets all the rules counts.
- **The gate writes a new comment on each run and then removes its earlier ones.** The answer to the new one says which account the token has. There is no request for that which we could rely on.
- **Azure DevOps: the job's own token**, which ends with the job.
- **Bitbucket: a repository access token**, with an end date. As on GitLab, there is none of the job. It can also approve and merge, because Bitbucket has no smaller right for comments. The gate has no code for either. **Everybody who may push can get this token**, because the pipeline's file comes from their branch and runs before a review. The gate cannot prevent that, and the page says so.
- **`emissiongate plan-strip`** makes a copy of a plan for the next job. It keeps the names of resources, and of the types that the gate knows the attributes that it reads. It puts a mark in place of every other value, also of an `id`: that of a `random_string` is the password. Equal values get equal marks, so what changed can still be seen. The key for the marks is new each time and kept nowhere.
- **The plan's own list of sensitive values is not enough**, because providers and people forget to mark them. So what is kept is a list, and not what is removed.
- **Bitbucket gets no HTML**, which it shows as text.
- **Commands for Azure's agent are broken in everything we print.** It reads `##vso[…]` anywhere in a line, also in the name of a resource.

## Consequences

- Nobody has tried it on either platform. The docs say so until somebody has.
- The two are stricter than the others, and need one more step at the start: somebody has to put IDs into the configuration.
- An attribute that the engine reads from now on has to be on the list of `plan-strip`. A test compares the two, and another compares the results for the plans of the corpus.
- On Bitbucket, a failed check stops a merge only with the Premium plan.
- Bitbucket Data Center has another API and is not supported.

## Alternatives

- **Everybody who may write a comment may accept.** In Azure DevOps that includes readers.
- **A token that may read everybody's rights.** It could also change them.
- **No acceptance there.** An increase that is wanted could then only pass if somebody raises the thresholds for everyone.
- **Encrypt the plan between the jobs.** The key would have to be in the job that runs the pull request's code. It is one more secret to look after, and the plan would still be there.
- **A vote** (approve, wait for the author). A vote has no text and says nothing of a commit.
