# ADR-0072: The gate as one job, for GitLab and Jenkins

- Status: accepted (2026-12-29, by the maintainer)
- Date: 2026-12-29
- Builds on ADR-0032 (the code host behind an interface), ADR-0031 (reading a customer's plan) and ADR-0022 (a result that cannot be trusted)
- Changes invariant 13, for GitLab only (below)

## Context

On GitHub the gate has two parts: *evaluate* handles the pull request without a token, and *publish* sets the check from a workflow that the pull request cannot change. GitLab and Jenkins have no such second part. A pipeline there is one thing, and its definition comes from the merge request unless somebody moves it.

GitLab has a commit status, but everybody who may push can set one with any name. A status of ours would prove nothing.

## Decision

- **One command, `emissiongate gate-job`, and its exit code is the check.** No status is set on GitLab.
- **It only reads a plan.** The job has a token, so it must run nothing that the merge request wrote. Sandbox planning is not offered here.
- **The platform says which commit is meant**, where it goes and whether it is open. It also says which commit the target branch is at. What is checked out must be exactly the merge of the two, or there is no result. The checkout's own branches are not asked: code that planned there could have set them. A plan that is a file of the repository, or a symbolic link, is refused.
- **The target branch is written in the trusted file.** Its configuration has the thresholds, so a merge request to a branch of one's own would bring its own.
- **The API's address is written in the trusted file** and not taken from `CI_API_V4_URL`, because a pipeline's variables can be replaced by whoever starts it.
- **An acceptance keeps the rules of invariant 14**: the label, and by the same person, who may push, a reason for exactly this commit. A review on GitHub belongs to a commit; a comment on GitLab does not. So the comment has to begin with the commit, with 8 characters or more. Comparing times instead would accept what was written just before a push. A comment that was changed later does not count: on GitLab a maintainer can change what somebody else wrote.
- **"May push" is the role Developer.** A protected branch can ask for more, as on GitHub.
- **Our comment cannot give commands.** GitLab runs a line that begins with `/`, such as `/merge`, with the rights of the token. We encode the slash, also in names from the plan.
- **What makes the check binding is documentation, not code.** The pipeline's file has to be in another project (GitLab), or be reviewed (Jenkins). [PIPELINES.md](../PIPELINES.md) says so first.
- **The files are examples**: a GitLab template in the form of a CI/CD component, and a shared library for Jenkins. The user's own project holds them, at a commit they choose.
- **In Jenkins, the token is a GitHub App's**, which lasts an hour. The gate finds its own comment by the App's ID.
- **The evidence has the platform**, because the comment differs. A run without it is from GitHub.

## The token on GitLab

Invariant 13 allows short-lived credentials only: the Actions token, OIDC federation, tokens of a GitHub App. **GitLab has nothing like it that can write a comment.** The job token can read merge requests and not write to them ([documentation](https://docs.gitlab.com/ci/jobs/fine_grained_permissions/), 29 December 2026). What is left is a project access token, which lasts days to a year.

So the invariant gets an exception: on GitLab, an access token for one project, with an end date, that only the gate's job can read. Without it the gate could only pass or fail there, with nobody able to accept, because who added a label cannot be asked with the job token either.

## Consequences

- Nobody has tried it on a real GitLab or Jenkins. The docs say so until somebody has.
- After an acceptance somebody has to start the pipeline again.
- GitLab's token has the scope `api`, which can do more than the gate needs. We found no smaller one for comments.
- Without *merged results pipelines*, a branch that is behind has to be rebased before it gets a result.
- **Azure DevOps and Bitbucket are not part of this.** As far as we could read, Azure DevOps does not tell a token whether *another* person may push, and Bitbucket has no labels on pull requests. Both need a decision about invariant 14 first.
- **A self-hosted GitHub App and a run task for HCP Terraform are not built.** Both need a web server, which ADR-0009 rules out, and the maintainer keeps that rule. The Action works across an organisation, with a central policy. A pilot that needs more can reopen this.
- In Jenkins the plan and the gate need two agents. Our example has them, and we cannot check it.

## Alternatives

- **A second pipeline for publishing on GitLab**, started by the first. The merge request would control what it hands over and whether it starts it, so it adds steps and no protection.
- **GitLab's external status checks.** They need the Ultimate licence, and a server that answers.
- **An approval on GitLab as the reason.** It has no text, and whether a push resets it is a setting of the project.
- **An emoji or the label alone.** Neither has a reason.
