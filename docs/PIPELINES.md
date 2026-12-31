# GitLab, Jenkins, Azure DevOps and Bitbucket

The gate as one job of a pipeline that has already planned the change. It reads the plan as JSON, writes a comment and passes or fails. It runs no OpenTofu and no code of the merge request.

> [!WARNING]
> The command `gate-job` is new in 0.9.0. **Nobody has run this on a real server of any of the four yet.** It is tested against made-up answers of their APIs, and written from their documentation as of 29 December 2026. Try it on a test project first, and [tell us](https://github.com/MohdJaved01/emissiongate/issues) what differs.

On GitHub without Jenkins, use [the Action](USING_THE_GATE.md): there a second workflow, which a pull request cannot change, sets the check.

## Can people get around it?

**The job itself is the check. So it is only as strong as the rule about who may change the pipeline.** By default the pipeline's file comes from the merge request's branch, and whoever writes the merge request can take the job out. The sections below say how to prevent that. If you do not, the gate informs people and stops nobody who wants to get past it.

Planning runs the merge request's code. Code that runs there can write any plan it likes. Give the plan job a role that can only read, and do not plan for people whom you do not trust ([more](PLAN_JSON.md#your-plan-job-must-be-safe-on-its-own)).

## GitLab

### 1. A project for the pipeline

Make a project that authors of merge requests can read and not change, for example `platform/ci`. Put two files there:

- `templates/gate.yml`: a copy of [ours](../examples/gitlab/templates/gate.yml).
- `estate.yml`: your pipeline.

```yaml
# estate.yml in platform/ci
stages: [plan, test]

include:
  - project: platform/ci
    ref: 0123456789abcdef0123456789abcdef01234567 # a commit of platform/ci
    file: /templates/gate.yml
    inputs:
      image: ghcr.io/mohdjaved01/emissiongate@sha256:… # the digest is in the release's notes
      target: main # its configuration has the thresholds

plan:
  stage: plan
  image: registry.example.com/platform/tofu:1.13 # yours, with OpenTofu or Terraform
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
  script:
    - tofu init -input=false
    - tofu plan -input=false -lock=false -out=plan.bin > /dev/null # it can print secrets into the log
    - tofu show -json plan.bin > plan.json
  artifacts:
    paths: [plan.json]
    access: none # the plan holds secrets in plain text, see below
    expire_in: 1 hour
```

**`access: none` does not keep the plan from everybody.** Nobody can download it from GitLab's pages or its API, but [GitLab says](https://docs.gitlab.com/ci/yaml/#artifactsaccess) that a CI/CD job can still get it with its job token. The gate needs that. Whoever can run such a job for this project could use it too, and read the passwords in the plan. So:

- set Settings → General → Visibility → *CI/CD* to *Only Project Members*, as GitLab advises, and keep the project's [job token allowlist](https://docs.gitlab.com/ci/jobs/ci_job_token/) short;
- or make [a copy without the secrets](#a-plan-without-its-secrets) in the plan job, and hand on only that.

On your own server, also give the input `api-url`, for example `https://gitlab.example.com/api/v4`. For several projects, write one file for each into a directory, and give the directory as `plan` ([names](PLAN_JSON.md#which-plans-to-give-it)).

### 2. The settings of the project with the infrastructure

| Setting | Value | Why |
|---|---|---|
| Repository → Protected branches | the target branch: nobody may push, only merge | the thresholds and the people who may accept are in its files |
| CI/CD → General pipelines → *CI/CD configuration file* | `estate.yml@platform/ci` | the merge request cannot change the pipeline |
| CI/CD → Variables → *Minimum role to use pipeline variables* | no one allowed | such a variable can replace the number of the merge request, or a setting of the gate |
| Merge requests → *Pipelines must succeed* | on | a failed job stops the merge |
| Merge requests → *Skipped pipelines are considered successful* | off | `[skip ci]` would be a way past it |
| CI/CD → General pipelines → *Skip branch pipelines for merge requests* (since GitLab 19.2, a beta) | on | without it, a green status that somebody sets by hand can count instead of the gate, see below |
| Merge requests → *Enable merged results pipelines* (Premium) | on | the plan is of the merged code |
| or, without it: Merge requests → *Merge method* | semi-linear history, or fast-forward | a branch that is behind has to be rebased before it can merge |

> [!WARNING]
> **Without *Skip branch pipelines for merge requests*, everybody who may push can probably get past the gate.** They push with `git push -o ci.no_pipeline`, so that the gate does not run, and set a green commit status themselves. GitLab then seems to count that status as the pipeline that must succeed. With the setting, only pipelines of the merge request count. We read this in GitLab's source code on 30 December 2026, and have not tried it on a server. On a GitLab before 19.2 we know of no setting against it: there the gate informs, and stops nobody who may push.

**The plan has to include what others have merged.** Otherwise it would undo that, and hide an increase. The job asks GitLab for both commits, and stops if what it runs on is not exactly the merge of the two. Then rebase, or start a new pipeline if you have merged results. Merge trains are not supported: they have other merge requests in them.

### 3. The token

The job writes the comment, and asks who accepted. A job token cannot do this. Make a **project access token** with the role *Developer* and the scope `api`. If you use [teams](CONFIGURATION.md#who-may-accept), it must be a group access token of the top group. On gitlab.com both need Premium; on your own server they do not. GitLab has no token that ends with the job and can write a comment. So give this one an early end date, and renew it.

Save it as the CI/CD variable `GITLAB_TOKEN`: **masked**, and with the **environment scope `emissiongate`**. The template's job names this environment, so it sees the token and the plan job does not. That matters, because the plan job runs the merge request's code. The scope `api` can do more than the gate does; we found no smaller one for comments.

- Do not mark it *protected*: merge requests come from branches that are not.
- The plan job must not have a `dotenv` report. With it, code in the plan job could set variables of the gate's job.
- **Merge requests from forks are not gated.** Their pipeline runs in the fork, whose owner decides what is in it. Turn forks off (*General → Visibility*), or do not merge from one before a member has started its pipeline in your project.
- Use a runner with containers (Docker or Kubernetes). On a shell runner, code that the plan job left behind could read the token.

### 4. Accept an increase

The comment says what to do. In short:

1. Add the label `eg/carbon-accepted` to the merge request.
2. The same person writes a comment that begins with the whole commit, and then gives the reason:

   ```text
   1a2b3c4d5e6f1a2b3c4d5e6f1a2b3c4d5e6f1a2b Needed for the launch in May
   ```

3. Run the pipeline again. GitLab does not do it for a label.

The rules are those of GitHub: a person and no bot, who may push (role *Developer* or higher), for exactly this commit. After another push it does not count. A comment that was changed afterwards does not count either, because a maintainer can change what somebody else wrote: write a new one. Your [policy](CONFIGURATION.md#who-may-accept) can ask for more. Two things differ:

- **A comment on GitLab belongs to no commit, so it has to name it**, with all its characters: another commit that begins the same is quickly made. The gate's comment has the line to copy. Internal notes do not count, because the reason is published.
- **A team in the policy is a group directly below the project's top group.** For `acme/platform/live`, `finops` is `acme/finops`. Only its own members count, not those of `acme`.

## Jenkins

For multibranch pipelines, with the pull requests on GitHub or GitLab. The agent needs Docker.

### 1. The library

Put the content of [`examples/jenkins`](../examples/jenkins) into a repository of its own that only maintainers can change. Add it in *Manage Jenkins → System → Global Trusted Pipeline Libraries*, for example with the name `emissiongate` and a commit as the default version. A library that belongs to a folder is not trusted.

### 2. The token

**GitHub:** a credential of the type *GitHub App*, for an App that is installed on this one repository, with *Pull requests: read and write*, *Contents: read* and *Metadata: read*. If your policy names [teams](CONFIGURATION.md#who-may-accept), add *Members: read* for the organisation. Jenkins makes a token of it that lasts an hour. In the credential, limit the access to this repository.

**GitLab:** a credential of the type *Username with password*. The password is the token from [above](#3-the-token), and the user name can be any word.

### 3. The pipeline

Discover pull requests with the strategy *merging the pull request with the current target branch revision*, so that the plan is of the merged code. Clone with the whole history.

```groovy
@Library('emissiongate') _

pipeline {
  agent none
  stages {
    stage('Plan') {
      when { changeRequest() }
      agent { label 'plan' } // no Docker and no credential of the gate here
      steps {
        sh '''
          set -eu
          tofu init -input=false
          tofu plan -input=false -lock=false -out="$WORKSPACE_TMP/plan.bin" > /dev/null # it can print secrets
          tofu show -json "$WORKSPACE_TMP/plan.bin" > "$WORKSPACE_TMP/plan.json"
        '''
        dir(env.WORKSPACE_TMP) { stash name: 'plan', includes: 'plan.json' }
      }
    }
    stage('Carbon') {
      when { changeRequest() }
      agent { label 'clean-docker' } // another machine, where no pull request's code runs
      steps {
        dir(env.WORKSPACE_TMP) { unstash 'plan' }
        emissiongate(
          repo: 'acme/live',
          plan: "${env.WORKSPACE_TMP}/plan.json",
          credentialsId: 'emissiongate',
          image: 'ghcr.io/mohdjaved01/emissiongate@sha256:…',
          target: 'main'
        )
      }
      post { always { cleanWs() } }
    }
  }
}
```

**The two stages need two agents.** Planning runs the pull request's code. A program that it leaves behind on the agent could read the gate's token, or use that agent's Docker. Agents that are made new for each build are best.

Add `gitlab: 'https://gitlab.com/api/v4'` for GitLab, or `github: 'https://github.example.com/api/v3'` for GitHub Enterprise Server.

### 4. Make it a rule

- **The `Jenkinsfile` comes from the pull request**, at least for people who may push. Ask for a review of it by its owners (`CODEOWNERS`), or keep it outside the repository, for example with the plugin [Remote Jenkinsfile Provider](https://plugins.jenkins.io/remote-file/).
- **Whoever can change the `Jenkinsfile` can use the credential**, whatever this library does. So the token should be for one repository.
- **On GitHub, require the status of the pull request's build**, `continuous-integration/jenkins/pr-merge`, and choose Jenkins' App as its source. The status of the branch's build ends in `/branch`: it skips these stages and is always green.
- **On GitLab, the step in Jenkins only informs.** Everybody who may push can set a status with the name that Jenkins uses. To stop a merge there, use the job for [GitLab](#gitlab).
- **Do not build pull requests from forks** with this pipeline.

To accept an increase, do what the comment says: on GitHub the label and a review, as [always](USING_THE_GATE.md#turning-a-red-check-green), on GitLab the label and [a comment](#4-accept-an-increase). Then build again by hand.

## Azure DevOps

For Azure Repos, in Azure DevOps Services. A server of your own has the same API, from version 7.1.

### 1. The template

Put [`gate.yml`](../examples/azure-devops/gate.yml) into a repository that authors of pull requests can read and not change. Then use it by commit:

```yaml
# azure-pipelines.yml in the repository with the infrastructure
resources:
  repositories:
    - repository: carbon
      type: git
      name: platform/ci
      ref: 0123456789abcdef0123456789abcdef01234567

jobs:
  - job: plan
    pool: { vmImage: ubuntu-latest }
    steps:
      - checkout: self
        persistCredentials: false
      - bash: |
          set -euo pipefail
          tofu init -input=false # install it first: Microsoft's machines may not have it
          tofu plan -input=false -lock=false -out="$AGENT_TEMPDIRECTORY/plan.bin" > /dev/null # it can print secrets
          tofu show -json "$AGENT_TEMPDIRECTORY/plan.bin" > "$AGENT_TEMPDIRECTORY/plan.json"
          mkdir "$AGENT_TEMPDIRECTORY/plans"
          docker run --rm --network none --user "$(id -u):$(id -g)" -v "$AGENT_TEMPDIRECTORY/plan.json:/plan.json:ro" \
            ghcr.io/mohdjaved01/emissiongate@sha256:… plan-strip /plan.json > "$AGENT_TEMPDIRECTORY/plans/plan.json"
      - publish: $(Agent.TempDirectory)/plans # without the plan's secrets: others can download it
        artifact: plan

  - template: gate.yml@carbon
    parameters:
      image: ghcr.io/mohdjaved01/emissiongate@sha256:…
      organisation: https://dev.azure.com/acme
      repository: live/estate
```

### 2. The settings

| Setting | Value | Why |
|---|---|---|
| Branch policies → *Build validation* | this pipeline, required, expires *immediately when the branch is updated* | a failed job stops the completion; a new plan after each merge |
| Branch policies → *Automatically included reviewers* | your platform team, required, for the paths `/azure-pipelines.yml` and `/.emissiongate/*` | the pipeline's file comes from the pull request, and could leave the job out. The other has the names of those who may accept, and the thresholds |
| Branch policies → *Require a minimum number of reviewers* | reset all votes when there are new changes | see below |
| Repository → Security → the project's build service | *Contribute to pull requests*: allow | the job writes the comment |
| Branch security of the target branch | nobody pushes to it directly | the people who may accept are named in its files |

The job uses its own token, `System.AccessToken`. It ends with the job. Do not map it into the plan job, and use agents that are new for each job, such as Microsoft's.

**The pipeline runs before anybody reviews its file.** Whoever may push can change the file and use this token in a step of their own. With *Contribute to pull requests* they can then write comments as the build service, and perhaps also vote: Microsoft's pages do not say whether that vote counts. So require reviewers who are named people or groups, and check that the build service is in none of them.

### 3. Who may accept

Azure DevOps cannot tell the gate who may push. So your configuration names the people, by the ID of their account:

```yaml
# .emissiongate/config.yml on the target branch
version: 1
gate:
  approval:
    approvers:
      users: [1b9f0d4e-0000-4000-8000-000000000000]
```

**Without such a list nobody can accept.** To find an ID, let the person try: the gate's comment then says which ID the policy does not name. Teams do not count here.

They accept with one comment. It begins with the label's text, then has the whole commit, then the reason. The gate's comment has the line to copy:

```text
eg/carbon-accepted 1a2b3c4d5e6f1a2b3c4d5e6f1a2b3c4d5e6f1a2b Needed for the launch in May
```

Then run the check again. A comment that was changed afterwards does not count, and neither does one for an earlier push.

## Bitbucket

For Bitbucket Cloud. Data Center has another API and is not supported.

1. Start from [our `bitbucket-pipelines.yml`](../examples/bitbucket/bitbucket-pipelines.yml). The first step plans, and leaves [a copy without the secrets](#a-plan-without-its-secrets) for the second.
2. Make a **repository access token** that may write pull requests, with an early end date. Bitbucket has none that ends with the step, and no smaller right for comments. **It could also approve and merge.** The gate has no code for that, but whoever gets the token can.

   **Everybody who may push to the repository can get it.** The pipeline's file comes from their branch and runs before anybody reviews it, so a step that they add can read the token. If you do not trust them with that, do not use the gate on Bitbucket. Make the token for this repository only, do not let its account push or merge to the target branch, and do not count its approval.
3. Make a deployment environment `emissiongate`, and save the token there as the secured variable `BITBUCKET_TOKEN`, not as a variable of the repository. The first step runs the pull request's code and must not see it. Bitbucket's pages do not say this in so many words, so check it: print `${BITBUCKET_TOKEN:+visible}` in the first step.
4. Name the people who may accept, [as for Azure DevOps](#3-who-may-accept). They accept with the same comment. Then run the pipeline again. Nobody may push to the target branch directly, because the names are in its files.
5. Require a successful build before a merge. **Only the Premium plan stops people who ignore it.** On the others it is a warning.
6. The pipeline's file comes from the pull request, and could leave the gate out. Ask for a review of `bitbucket-pipelines.yml` and of `.emissiongate/` by their owners.

Three things to know:

- Pull requests from forks do not start a pipeline.
- Bitbucket runs one step at a time for an environment. If two pull requests are checked together, it halts the second one: resume it, or run it again.
- Bitbucket's pages do not say how long a comment may be. If it refuses ours for a very large change, the job ends with exit code 2 and the comment is in the evidence.

## A plan without its secrets

A plan has passwords and keys in plain text. In Azure DevOps and Bitbucket, others can download what one job leaves for the next. So make a copy for the gate:

```bash
emissiongate plan-strip plan.json > safe.json
```

It keeps the names of all resources. Of those that the gate knows, such as instances and databases, it also keeps the attributes that it reads: types, sizes, regions, tags, IDs and ARNs. Every other text or number becomes a mark, such as `~5f2b…`. Equal values get equal marks, so the gate still sees what changed. With the plans that we test with, its result is the same as for the original. The marks are different each time.

What others can still see:

- **Names**: of resources and modules, the keys of `for_each` and of maps, and tags. Do not put secrets or personal data there.
- **ARNs**, which have the number of your AWS account.
- `true`, `false` and `null`, and which values are equal. An author of a pull request could put guesses into the code and compare their marks with that of a password.

**The log of the plan job is as readable as the file.** `tofu plan` prints what no provider has marked as sensitive, so our examples throw that output away. The errors of a plan that fails are still shown, and can quote a value.

## What the job answers

| Exit code | Meaning |
|---|---|
| 0 | below the threshold, or accepted. Also if nothing could be evaluated and the policy says `not_evaluated_conclusion: neutral` |
| 1 | a person has to accept the increase, or nothing could be evaluated: the comment says which |
| 2 | no result: the log says why. For example, there was a newer push, the target branch has moved on, the merge request goes to another branch, or the platform did not answer |

The thresholds come from `.emissiongate/config.yml` on the **target branch** ([CONFIGURATION.md](CONFIGURATION.md)). **The colour of the job is the answer, not the comment.** If the job gives no result, or nothing is left to say after another push, the comment is still the one from before.

The evidence is kept as the job's artefact, without the plan, and can be [checked and replayed](EVIDENCE.md) as any other.

There are [no suggestions](PLAN_JSON.md#which-plans-to-give-it), because the job plans nothing. `emissiongate deliver` and `sync-feedback` work with GitHub only.

## Other systems

The same command works in any pipeline that has a plan, and a checkout of the merged code with its whole history:

```bash
export GITHUB_TOKEN=… EG_DATA_ORIGIN=customer
emissiongate gate-job --plan plan.json --repo acme/live --pr 7 --target main --keep evidence
```

It works for code on GitHub, GitLab (`--gitlab`), Azure Repos (`--azure`) and Bitbucket Cloud (`--bitbucket`).
