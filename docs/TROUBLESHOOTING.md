# Troubleshooting

For someone whose pull request has an unexpected comment, or none. If **all** pull requests have the same problem, go to the [runbooks](RUNBOOKS.md#the-check-is-red-for-everyone).

## There is no comment

| Look at | Because |
|---|---|
| Does the pull request change a `.tf`, `.tofu` or `.tfvars` file? | without one, the workflow does not run |
| Are both workflow files on the **default branch**? | the second one runs only from there. Merge them first, then push to the pull request again |
| *Actions* → `emissiongate-gate`: did it run, or does it wait for approval? | GitHub asks a maintainer to approve the first run of somebody new |
| *Actions* → `emissiongate-publish`: is there a run at all? | the first workflow must be named `emissiongate-gate`, in the file `emissiongate-gate.yml` |
| Is there a check without a comment? | then nothing in the plan changed, for example only a code comment |
| Does the log of publish say HTTP 403? | then its `permissions` were changed. Compare with the [example](../examples/workflows/emissiongate-publish.yml) |

A required check that stays "expected" has the same causes. The first row is the usual one: a pull request that changes no infrastructure gets no check, so a required one waits for ever. Before you require the
check, take the `paths` filter out of `emissiongate-gate.yml`.

## "Not evaluated"

The comment has a code. All of them are in [Operations](OPERATIONS.md#reasons). The usual ones:

### `unsafe_configuration`

The gate plans the code of strangers, so it plans only what cannot reach out. The comment names the file and the line.

| It says | Do |
|---|---|
| `data sources are not planned` | the value has to come from the cloud, so give the gate [a plan of your own](PLAN_JSON.md) |
| `non-local module source` | the same. Modules in the same repository, `./` or `../`, are planned |
| `remote backend or cloud block` | the same |
| `provider … is not in the vetted mirror` | the same. Only `hashicorp/aws` is there |
| `the root module has no default provider "aws" block` | add one, with its `region`, to the directory that is planned |
| `reads a file outside the configuration` | move the file into the directory, or give a plan of your own |
| `function … is not in the allowlist` | write it without that function, or give a plan of your own |

### `plan_failed`

OpenTofu could not plan it. The comment has its error.

- **A variable without a value.** Give it a default, or name the file with the values in [`projects`](CONFIGURATION.md#several-projects).
- **The version of the AWS provider.** The image has [one version](COMPATIBILITY.md#what-it-reads), of 6.x. Code that asks for `~> 5.0` cannot be planned: raise it, or give a plan of your own.
- **The base does not plan.** Both sides are planned, so an error that is already on the default branch stops every pull request.

### `unlisted_change`

Code changed that belongs to no project in your list. Add its directory to [`projects`](CONFIGURATION.md#several-projects).

### `nothing_quantifiable`, or many resources "not quantified"

| It says | Do |
|---|---|
| `unknown: region` | set the provider's region as text, or as a variable that has a value in the plan |
| `instance type … not in …` | nothing. There is no published figure, and the gate does not guess one |
| `unknown: launch template version` | let the group use `$Latest`, or the `latest_version` of a template in the same plan |

## "Refused"

| Reason | Do |
|---|---|
| `workflow_untrusted` | your pull request changes `.github/`, or does not target the default branch. Put the workflow change into a pull request of its own, which a maintainer merges |
| `configuration_refused` | `emissiongate config validate .emissiongate/config.yml` names every problem |
| `evaluation_unusable` | open the log of `emissiongate-gate`. It failed, or left nothing |

## I accepted it, and it is still red

The comment says why it does not count. Usually:

- the review came before the last push. Review again;
- label and review are by different people, or by a bot;
- the person has no write access;
- it is production, or a resource without an `Environment` tag, and the author accepted it. Somebody else has to, or [change the rule](POLICY_COOKBOOK.md#i-work-alone);
- the review has no text, or too little.

## The figure looks wrong

- **It is a range.** The load is assumed. [Give the gate measured loads](USING_THE_GATE.md#loads).
- **It is much larger than the change.** One plan against real state also has what was merged and not applied, and what somebody changed by hand. The comment says so.
- **It differs from AWS's own report.** That one counts other things: [methodology](METHODOLOGY.md).
- **Something else.** [Tell us](../SUPPORT.md), with the comment and without anything secret. A wrong figure is as serious to us as a security bug.

## On my machine

| It says | Do |
|---|---|
| OpenTofu is not found, or there is no provider mirror | use the [Docker command](QUICKSTART.md#1-try-it-on-your-machine), or do the [setup](LOCAL.md#setup-without-docker) |
| `the default branch is not known` | `--base NAME`, or `git fetch origin` |
| nothing changed, although you changed something | it reads commits. Commit first |
| Windows blocks `emissiongate.exe` or the provider | WSL, or the Docker command |
