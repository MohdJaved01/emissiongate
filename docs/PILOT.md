# Pilot guide

For an organisation that wants to find out whether EmissionGate is useful to it. A pilot takes four to six weeks: first the check only informs, then it may stop a pull request. Before you start, read what
[is not finished](ENTERPRISE_READINESS.md#where-we-stand).

It costs nothing and there is no contract. You run everything, and we get nothing from you unless you send it.

## Who and what

| | |
|---|---|
| Repositories | one to three, with OpenTofu or Terraform code for AWS and at least five infrastructure pull requests a week together. Fewer say little after a month |
| A sponsor | decides at the end whether it stays |
| A maintainer | adds the workflows, sets the thresholds, looks at red checks. Two hours in the first week, then about half an hour a week |
| Security | reads [the security overview](compliance/SECURITY_OVERVIEW.md) before anything is installed |

## Week 0: install

1. Pick the mode: [does your code plan without network](QUICKSTART.md#2-add-it-to-a-repository)?
2. Add the workflows, with the policy ["inform, and stop nothing"](POLICY_COOKBOOK.md#inform-and-stop-nothing). **Do not require the check.**
3. Write down how long it took, from the first page you read to the first comment on a pull request.
4. If you can, give it [measured loads](USING_THE_GATE.md#loads). Without them most figures are ranges.
5. Set `retention-days: 90`. The numbers at the end come from the runs' artefacts.
6. Tell the teams: what the comment is, that it stops nothing yet, and where to say that it is wrong.

## Weeks 1 to 3: inform

Once a week, look at the comments of that week and write down, for each one that seems wrong:

| Count it as | When |
|---|---|
| wrong figure | the type, number, region or hours it read are not what the code says |
| wrong suggestion | it could not be done, for a reason the code or its tags show |
| not wanted | right, but the team has a reason that the gate cannot know. Not an error: [suppress it](POLICY_COOKBOOK.md#no-suggestions-for-some-resources) |
| not evaluated | the comment has a code. Fix the common ones first |

A wrong figure is worth [telling us](../SUPPORT.md) at once.

**Go on only if** at least nine of ten infrastructure pull requests were evaluated, no wrong figure is unexplained, and the check never held anybody up.

## Weeks 4 to 6: ask

1. [Choose thresholds](POLICY_COOKBOOK.md#find-the-right-threshold) from what you have seen.
2. Name who accepts, and who has [break-glass](CONFIGURATION.md#break-glass).
3. Whether you make the check **required** is your decision. We advise against it on production infrastructure before 1.0. If you do, take the `paths` filter out of the first workflow, so that every pull request gets a check, and
   keep the [way back](RUNBOOKS.md) at hand.

## Measure

Download the artefacts of the publish workflow and the list of merged pull requests, then add them up. Needs a version after 0.7.0.

```bash
gh api --paginate "repos/OWNER/REPO/actions/workflows/emissiongate-publish.yml/runs?event=workflow_run&created=>=2027-01-04&per_page=100" \
  --jq '.workflow_runs[] | select(.conclusion != "skipped") | .id' |
  while read -r run; do
    gh run download "$run" --repo OWNER/REPO --name "emissiongate-publish-$run" --dir "runs/$run" || echo "no result from run $run"
  done
gh pr list --repo OWNER/REPO --state merged --limit 1000 --json number,headRefOid > merged.json

emissiongate evidence summary runs --merged merged.json
```

Take the artefacts of exactly this workflow, as above. Its runs use the file of the default branch, so no pull request can write one. An artefact of another workflow can have the same name and anything in it. GitHub lists at
most 1,000 runs for a question, so for more, ask for shorter periods.

The command checks every run first, and stops if one was changed or is not complete. That does not show *who* wrote a run. The summary has numbers only: no names of people, repositories or resources. `--json` gives the same for a program.

| Question | From |
|---|---|
| How long did it take to install? | your note of week 0 |
| How much of our infrastructure does it see? | "Resources with a figure" |
| Does it hold us up? | "Seconds for an evaluation", "not evaluated", the runs with a reason |
| How often is it wrong? | your weekly count, divided by the comments |
| How often does it ask, and do people answer? | "needed an acknowledgement", "were accepted" |
| Does anybody follow a suggestion? | "with a suggestion that later had it" |
| Did it change anything? | the table "Merged" |

**Read the two tables of figures apart.** *Proposed* is what pull requests would have changed. *Merged* is what was merged, and still an estimate for a year of running. A suggestion that was made is not a saving. And a pull request might
have been written the same way without the gate: a pilot cannot show that. [What you may say](compliance/CARBON_CLAIMS.md).

## Decide

| | It stays, if | Yours |
|---|---|---|
| Pull requests evaluated | 90% or more | |
| Resources with a figure | 80% or more | |
| Wrong figures | none open | |
| Seconds, 95th percentile | 60 or less | |
| The teams | would miss it | |
| Merged pull requests that nobody accepted, or that had no evaluation | you know why, for each | |

The limits are our proposal. Agree on yours before week 1, not after.

## Tell us, if you want

Version 1.0 needs [two organisations](ENTERPRISE_READINESS.md#definition-of-production-ready-10-exit-criteria) that ran this for four weeks as a required check. If you would like to be one, open an
[issue](https://github.com/MohdJaved01/emissiongate/issues) without anything confidential in it. Useful to us are the summary above, the time to install, your count of wrong results, and what annoyed you.

We publish results only with your written consent, without your name unless you want it, and with *proposed* and *merged* apart.
