# Plan-JSON mode: use the plan your pipeline already makes

If your pipeline plans pull requests with real state, EmissionGate can read that plan. It then runs no
OpenTofu or Terraform and no code from the pull request, and it needs no cloud access. Use this mode when
the [sandbox mode](USING_THE_GATE.md) reports "not evaluated" because your code uses remote modules, data
sources or other providers.

> [!WARNING]
> Not for production use before 1.0; see [ENTERPRISE_READINESS.md](ENTERPRISE_READINESS.md). The factors
> are for AWS. A resource without a figure is listed as "not quantified" or "not assessed".

## Which plans to give it

| You give | It compares | Use it when |
|---|---|---|
| `--plan-json plan.json` | the resources before and after applying this plan | you plan the pull request against real state |
| `--base-plan a.json --head-plan b.json` | the states the two plans end in | the figure must be the pull request's alone |

**Several projects:** give a directory instead of a file, with one `.json` file for each project. The file's name is the
project's name, and nothing else may be in the directory. A name has at most 100 letters, digits, spaces and `._-()`. The comment then has a section for each. With `--base-plan` and
`--head-plan`, both directories need the same names.

One plan against real state measures **what applying it would do**. That includes changes that were merged
but not applied yet, and undoing changes made by hand. The comment says so.

**Plan the merged code, not the pull request's last commit.** On GitHub that is what `actions/checkout` gives in a `pull_request` workflow, if you name no `ref`. A branch that is behind lacks what others merged. Its plan undoes that,
and an increase can disappear behind it. With two plans, the base is the default branch and the head is the merged code. The gate cannot see which commit a plan was made of.

Make the file with either tool:

```bash
tofu plan -out=plan.bin && tofu show -json plan.bin > plan.json
```

- **The file holds secrets in plain text**: passwords, keys and variables, also those marked sensitive.
  Read it in the job that made it. Do not upload it, commit it or print it.
- **The job's log is as readable as the repository**, and `tofu plan` prints there what no provider has marked as sensitive. So our examples add `> /dev/null`. Errors are still shown, and they can quote a value.
- Write it **outside any git checkout**, for example to a temporary directory. With `--ci` the gate
  refuses one inside a checkout, because a pull request could have committed it.
- **If one project's plan fails, stop the job.** The gate sees only the files in the directory, and cannot know that one is missing.
  It can if your [configuration](CONFIGURATION.md#several-projects) lists the projects: name each file after its project, with `-` for
  `/`, and a changed project without a plan is "not evaluated". The top directory then needs a `name`.
  With such a list, a single plan file is used only if one project has changed and the plan has the resources of that one
  alone. Otherwise give a directory.
- **Plan everything, never with `-target`.** The gate refuses a plan that ended in an error, and a Terraform
  1.8 or later plan that says it is incomplete. An OpenTofu plan made with `-target` does not say so, and the
  gate cannot tell: what was left out is missing from the result.
- With AWS provider 5 or older, a region set by a variable is often not in the plan. New resources are then
  "not quantified". Provider 6 states the region of every resource.
- It reads `format_version` 1.x, up to 256 MiB. CI tests it on plans from the OpenTofu version in
  the [Dockerfile](../Dockerfile), and on one from Terraform 1.9.8.

There are no suggestions in this mode: a suggestion is only made after a plan of it has passed.

## Your plan job must be safe on its own

Planning runs the pull request's code: a provider or an `external` data source can execute anything, with
the job's credentials. EmissionGate cannot make that job safe, and it trusts the plan it gets. So do not plan
pull requests from forks, and give the job a role that can read the state and the resources and nothing more.

## GitHub Actions

Copy [`emissiongate-gate.plan-json.yml`](../examples/workflows/emissiongate-gate.plan-json.yml) as
`emissiongate-gate.yml`, and [`emissiongate-publish.yml`](../examples/workflows/emissiongate-publish.yml),
to `.github/workflows/` on the default branch. Both must name the same commit.

If you already have a plan job, check that it plans the merge of the right commit into the target branch as it is now, as that workflow does. Then add two steps to it: write the plan as JSON, and run the Action.

```yaml
      - run: tofu show -json plan.bin > "$RUNNER_TEMP/plan.json"
      - uses: MohdJaved01/emissiongate@9bc45d21cadd1bbce5cedfbdc82ee0455bc5dc02 # v0.10.0
        with:
          command: evaluate
          path: . # the checkout: fetch-depth 0, persist-credentials false
          plan-json: ${{ runner.temp }}/plan.json
          data-origin: customer
```

For several projects, write one file for each and give the directory. `set -e` stops the job if one plan fails:

```yaml
      - run: |
          set -e
          mkdir "$RUNNER_TEMP/plans"
          for dir in network app; do
            (cd "$dir" && tofu init -input=false && tofu plan -input=false -lock=false -out="$RUNNER_TEMP/plan.bin" > /dev/null)
            (cd "$dir" && tofu show -json "$RUNNER_TEMP/plan.bin" > "$RUNNER_TEMP/plans/$dir.json")
          done
```

The publish workflow waits for a workflow named `emissiongate-gate` in the file `emissiongate-gate.yml`. For
a job in another workflow, change both in `emissiongate-publish.yml`. A fork's pull request is
skipped, so a required check stays pending there and a maintainer has to decide.

## GitLab, Jenkins, Azure DevOps and Bitbucket

They have [a page of their own](PIPELINES.md).

## Other platforms

These need the `emissiongate` command where the plan runs. Install the wheel of a [release](https://github.com/MohdJaved01/emissiongate/releases), or
use its image. The commands below post the comment themselves (`--post`) with a GitHub
token. They set no check run: the command's exit code is the result, and 1 means that an acknowledgement
is needed or that nothing could be evaluated.

**None of these has been run on its platform yet.** They follow each platform's documentation as of 23
December 2026. Where it does not say something, neither does the recipe.

### Atlantis

Atlantis documents `$PLANFILE`, `$SHOWFILE`, `$HEAD_COMMIT`, `$PULL_NUM`, `$BASE_REPO_OWNER`, `$BASE_REPO_NAME` and
`$BASE_BRANCH_NAME` for `run` steps. A step that exits with an error stops the workflow
([custom workflows](https://www.runatlantis.io/docs/custom-workflows.html)). Run the server with `--checkout-strategy=merge`. By default Atlantis plans the branch as it is, and
[merges it only with that setting](https://www.runatlantis.io/docs/checkout-strategy.html). The script stops if the plan is not of the merged code. This goes in the server's `repos.yaml`, not
in the repository, so a pull request cannot change it:

```yaml
workflows:
  carbon:
    plan:
      steps:
        - init
        - plan
        - run: /usr/local/bin/emissiongate-atlantis
```

```bash
#!/usr/bin/env bash
# /usr/local/bin/emissiongate-atlantis, on the server. `tofu` or `terraform`, whichever made the plan.
# GITHUB_TOKEN must hold a token that may comment on the pull request and read its reviews.
set -euo pipefail
checkout="$(git rev-parse --show-toplevel)"
dir="$(mktemp -d)" # outside the checkout, and removed: the plan holds secrets
trap 'rm -rf "$dir"' EXIT
tofu show -json "$PLANFILE" > "$dir/plan.json"
[[ "$(git remote get-url origin)" =~ [/:]"$BASE_REPO_OWNER/$BASE_REPO_NAME"(\.git)?$ ]] || { echo "origin is a fork" >&2; exit 1; }
git fetch --quiet origin "refs/heads/$BASE_BRANCH_NAME"
base="$(git rev-parse FETCH_HEAD)"
for commit in "$base" "$HEAD_COMMIT"; do
  git merge-base --is-ancestor "$commit" HEAD || { echo "not a plan of the merged code; plan again" >&2; exit 1; }
done
cd "$dir"
export EG_RUNS_DIR="${EG_RUNS_DIR:?a directory for results, outside any checkout}" EG_DATA_ORIGIN=customer
emissiongate gate --ci --plan-json "$dir/plan.json" --estate-dir "$checkout" \
  --base "$base" --head "$HEAD_COMMIT" --config-from-base \
  --pr "$PULL_NUM" --repo "$BASE_REPO_OWNER/$BASE_REPO_NAME" --post
```

When an acknowledgement is needed, the plan step fails. After the label and the review, comment
`atlantis plan` to run it again. The thresholds come from
the target branch's `.emissiongate/config.yml`, over the shipped ones ([CONFIGURATION.md](CONFIGURATION.md)).

Atlantis runs this once per project, and each run updates the same comment, so the last project's
result is the one that stays. Use it where a pull request plans one project. For several, plan them in one CI job and give
the gate the directory.

### Terramate

Terramate has no step after a plan. Run the gate as a second command over the same stacks, as its own
[preview workflow](https://terramate.io/docs/cli/automation/github-actions/preview-workflow) does. In
GitHub Actions:

```bash
mkdir "$RUNNER_TEMP/plans"
terramate run --changed -- tofu plan -input=false -out=out.otplan > /dev/null
terramate run --changed -- bash -c 'name="${PWD#"$GITHUB_WORKSPACE"/}"; tofu show -json out.otplan > "$RUNNER_TEMP/plans/${name//\//-}.json"'
```

Then run the Action's step as above with `plan-json: ${{ runner.temp }}/plans`. Each file is named after its stack's directory,
with `-` for `/`. Skip the Action when no stack has changed: an empty directory is "not evaluated".

### HCP Terraform and Terraform Enterprise

The plan's JSON is available from the API, `GET /runs/:id/plan/json-output`. The token has to belong to a
user, or to a team with admin access to the workspace; organisation tokens do not work
([Plans API](https://developer.hashicorp.com/terraform/cloud-docs/api-docs/plans)). From a CI job that
knows the run ID:

```bash
curl -sSf --location --header "Authorization: Bearer $TFC_TOKEN" -o "$RUNNER_TEMP/plan.json" \
  "https://app.terraform.io/api/v2/runs/$RUN_ID/plan/json-output"
```

The API answers 204 with no content until the plan is finished. The gate then says that the file is
not JSON. Use the full plan, not the redacted one. An agent's `terraform-post-plan`
[hook](https://developer.hashicorp.com/terraform/cloud-docs/agents/hooks) could do the same without a token,
but the documentation names no path for the plan, so there is no recipe for it here.

### Spacelift and env0

Both can run commands after a plan: `after_plan` in
[Spacelift](https://docs.spacelift.io/concepts/configuration/runtime-configuration), and `terraformPlan: after`
or `opentofuPlan: after` in [env0](https://docs.envzero.com/docs/custom-flows). The pages we read name no path
for the plan file and no variable for the pull request's number, so check both in your
own account first. The command is the last one of the Atlantis script. Without a pull request number, leave
out `--pr`, `--repo` and `--post`, and read the result from the log.

## Try it locally

No checkout and no token needed:

```bash
emissiongate gate --plan-json plan.json
```
