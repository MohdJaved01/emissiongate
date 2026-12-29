# Privacy

Which data EmissionGate handles, where it goes and who is responsible. As of 28 December 2026. Not reviewed by a lawyer.

**Nothing phones home.** EmissionGate sends no usage data, no crash reports and no identifiers, does not look for updates, and the project has no server that could receive any.
You run it, so the data stays with you and with the providers you already use.

## Where it connects to

| Address | When | What is sent |
|---|---|---|
| `api.github.com`, or your own GitHub Enterprise Server | the gate's publish job | the comment, the check, and questions about the pull request, its reviews, and the rights and teams of people who accept |
| your GitLab or Azure DevOps, at the address that you give, or `api.bitbucket.org` | the gate's job, if you [use one of them](../PIPELINES.md) | the comment, and questions about the pull request, its labels and comments, and on GitLab the rights and groups of people who accept |
| `api.github.com`, or your GitHub Enterprise Server | `deliver` and `sync-feedback`, which you run with a token of yours | the fixes as branches and pull requests, with the names, figures and evidence in them, and questions about them, the gate's predictions and who approved |
| the model's server, `localhost:11434` unless you set another | the sweep, if you switch a model on | names, types, regions and average load of resources, and what is to be decided ([what exactly](../adr/0051-what-the-sweeps-model-may-see.md)). Your policy has to allow any other machine |
| your company's model endpoint, if you set one | the sweep, if your policy allows it | the same, and the key that you give ([ADR-0071](../adr/0071-a-companys-model-endpoint-and-the-bake-off.md)) |
| your S3 bucket, and Sigstore's public log if the repository is public | only if you add our [example workflow for evidence](../../examples/workflows/emissiongate-evidence.yml) | the evidence to your bucket; to Sigstore a signature with the repository's name and a hash |
| `api.carbonintensity.org.uk` | only the command `grid-snapshot`, which people run by hand | nothing about you: a region of Great Britain and dates |

There is nothing else in our code. [Tests](../../tests/security/test_privacy.py) fail if another part of it uses a network library or names another address, and if the gate's own process tries to connect while it calculates from a plan.
They do not look inside the programs it starts: git, which is told not to fetch, and OpenTofu, which reads its provider from the disk. In the Action, the job that calculates has no network at all, whatever a program tries.
**In versions up to 0.6.1 there is a gap**, found on 28 December 2026. CodeCarbon, the library that estimates the program's own energy, obeys a `.codecarbon.config` file in the working or home directory, and `CODECARBON_…` variables. They can make it
send details of the machine (processor, memory, operating system, energy used) and the user's login name to any address, and create or replace files with the user's rights, which can lead to running code. A branch that you check out can bring such a
file, so this concerns `gate --local` and the pre-push hooks most. The Action is not affected: its container does not start in the repository, and has no network. Version 0.6.2 ignores all of these settings. With an older version, look for the file
before you run EmissionGate on somebody else's branch.

*Installing* it is a different matter: your runner downloads it from GitHub (`ghcr.io` for the image) or, for the Python package's dependencies, from PyPI. If your
runner builds the image itself, it also contacts Docker Hub and Debian. They see the address of your runner. You can use a mirror.

## Which data

| Data | Personal? | Where it is |
|---|---|---|
| Logins of people who accept an increase, or tried to | yes | comment, check, the job's log and summary, ledger, evidence |
| The reason they wrote | it can be | the same places |
| Logins in your policy; owners and reasons of your suppressions | yes | your repository; evidence |
| IDs of accounts instead of logins, on Azure DevOps and Bitbucket | yes | the same places as logins |
| Teams of people who accept, if your policy names teams | yes | ledger, evidence |
| Number and commit of the pull request | it leads to the author | comment, ledger, evidence |
| Login of who opened the pull request | yes | nowhere: it is only compared, and the ledger says "the same person" or not |
| Login, on the computer, of whoever starts a sweep | yes | ledger and report in `runs/` |
| Names, addresses and tags of resources, file paths | only if you put a person's name in them | comment, ledger, evidence |
| Billing exports, telemetry, prices | no | only where you keep them. The evidence has the few values that a figure was made from |
| Plans | they can hold secrets | read in the job. Only hashes and the needed attributes are kept |

It does not use names or e-mail addresses from commits, and does not need special categories of data (Article 9 GDPR).
It makes no decisions about people: what it judges is a change to infrastructure.

## How long it is kept

| Where | How long | Who decides |
|---|---|---|
| Artefacts of the workflow run | 90 days, unless you set `retention-days`; GitHub's own limits apply. In our GitLab template 90 days, in Jenkins as long as the build | you |
| Log and summary of the workflow run; both show the comment | GitHub's retention for logs, a setting of the repository. `retention-days` does not change it | you |
| Comment, check and review on the pull request | as long as the pull request exists | you |
| Files on a machine where somebody runs it, `runs/` | until somebody deletes them | you |
| Your archive | what you set | you |

Do not put names into an archive that nobody can delete from: `emissiongate evidence pseudonymise` makes a copy without them ([how, and what it cannot do](../EVIDENCE.md#personal-data)).

## Who is responsible

- **You are the controller** of the data in your repositories, as you are without EmissionGate. The platform that has your code is your processor, under your contract with it.
- **We are neither controller nor processor of it**: we never have it. So there is no data processing agreement to sign and there are no subprocessors. That is our reading; [a lawyer has to confirm it](LEGAL_QUESTIONS.md).
- **The documentation site** is on GitHub Pages. It loads nothing from other hosts and has no analytics. GitHub sees the address of whoever opens it, under its own privacy statement.
- **For this project's own repository it is different.** Whoever opens an issue or a pull request, or signs off a commit, publishes their name, login and address on GitHub, for good:
  a commit cannot be changed later without changing all that follow. GitHub has a private address that you can use for commits.
- **Requests from people** (access, deletion): look for the login in comments, logs and summaries of runs, artefacts and your archive.

## If something goes wrong

A comment or an artefact holds something it should not? Delete it on GitHub, with the log and the workflow run, change any secret that was in it, and tell us [privately](../../SECURITY.md) if EmissionGate was the reason. Do not send us the data.
