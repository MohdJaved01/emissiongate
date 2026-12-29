# ADR-0068: The sweep's pull requests are opened by a step of its own

- Status: accepted (2026-12-29, by the maintainer)
- Date: 2026-12-29
- Builds on ADR-0003 (a fix is a pull request), ADR-0032 (the code host), ADR-0050 (suppressions), ADR-0051 (what was left for live pull requests) and ADR-0067
- Changes no invariant

## Context

The sweep writes drafts to files. To open them as pull requests it needs a token that can write to a repository. The run that reads the plan, plans code and may ask a model should not have that token. Whoever approves should also be able to
read what will be opened, and not only a budget.

## Decision

- **Two commands, as in the gate.** `emissiongate run` finds and drafts, without a token. `emissiongate deliver RUN` opens the drafts of a finished run. It plans nothing, computes nothing and asks no model. `run --mode live` goes.
- **A person approves between the two.** In a terminal they answer a question or give `--approve`. In GitHub Actions, `deliver` runs in an environment with required reviewers. It asks GitHub who approved this run, writes the name to the
  ledger, and stops if nobody did. `--approve` does not work there, or in any other CI. A run that is started again keeps its old approvals at GitHub, so `deliver` only works in the first attempt.
- **What a person reads is what is written.** The text of a draft has the whole change. `deliver` compares it with the files, and a change that is too long to show is not opened.
- **Off until a repository says so**, on its default branch: `sweep: {pull_requests: true}` in `.emissiongate/config.yml`. An organisation's `pull_requests: false` switches it off for everyone, and no repository can switch it on again.
- **Limits** (`sweep` in the configuration): how many of our pull requests may be open, how many may be opened in seven days, and quiet hours. A repository can only make its organisation's stricter.
- **What must hold before anything is written:**
  - the run's evidence is intact, the run is of a commit of this repository's default branch, and not older than seven days;
  - nothing in the planned directory, and no OpenTofu file anywhere, has changed on the default branch since that commit. A file of another kind outside the directory, such as a template that a module reads, is not noticed;
  - each file is on the default branch exactly as the run read it. GitHub checks this again: a write names the version that it replaces;
  - the policy still says the same about fixes, and the suppressions of now allow it;
  - no fix of the same resource was merged after the first hour of the loads that this one is based on. They would partly be of the size it had before. When a merged fix is applied is not known.
- **One pull request for a resource and a kind of fix.** The branch has a fixed name. If a pull request from it is open, or somebody closed one without merging, there is no second one. To get it proposed again, delete nothing: a merged one
  does not count, and for a closed one a person opens it again.
- **What it writes:** one branch, the files of the fix in it, one pull request with labels. Never a push to a branch that somebody else made, no force push, no merge, no approval. If it fails halfway, the next run finds its branch and goes on,
  if the branch has exactly what it would have written.
- **The adapter for this is a class of its own.** The gate's adapter cannot write to a repository's contents, and a test says so.
- **`sync-feedback` reads what became of them**: merged, closed, open. A closed one with a label `eg/false-positive`, `eg/needs-context` or `eg/wrong-fix` becomes a suppression for 180 days, proposed as a pull request on `.emissiongate/config.yml`. People
  merge that one too, and someone approves before it is opened. The file keeps everything else that is in it; if that is not certain, nothing is proposed.
- **It fetches the gate's predictions** for merged pull requests, by head commit, for `calibrate`. They come from what the publish workflow kept, known by the path of its file, and only if it had not refused the result. The evaluate job's artefact is made by the pull request's own workflow, so it only says which run to look for.

## Consequences

- The token is a GitHub App's installation token, or a person's own in a terminal: contents and pull requests write, on the repositories that take part. With the Actions token (`github.token`) the gate's workflow would not start on our pull requests, because GitHub starts no workflow
  for what that token does.
- CODEOWNERS and branch rules hold as for everyone: we ask for no exception.
- A busy repository may change between the run and the approval. Then nothing is opened for that directory, and the next run finds it again.
- Whoever has write access can stop a fix, with a branch or a pull request that has its name, or fill the limits. They could also just close ours, so we accept it.
- Merged is not measured. `feedback.json` keeps proposed and merged figures apart, and `calibrate` compares with the load after the deploy.

## Alternatives

- **One command that does all.** Simpler to call, but the token would be in the process that runs OpenTofu, and the approval would come before anyone can see the drafts.
- **Commits through git and a push.** It needs a clone with credentials. GitHub's API makes commits that GitHub signs, and refuses a write on top of a file that has changed.
