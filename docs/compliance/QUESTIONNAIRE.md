# Answers for security questionnaires

Short answers by topic, for you to copy into your own form. As of version 0.10.0 and 30 December 2026.

Questionnaires such as the SIG (Shared Assessments) and the CAIQ (Cloud Security Alliance) belong to their publishers, so their questions are not repeated here. Both are made for service providers. For software
that you run yourself, most of their questions are about *your* environment.

## The supplier

| | |
|---|---|
| Who makes it? | one person, [Mohd Javed](../../GOVERNANCE.md), as a personal project. There is no company behind it |
| Contract, SLA, insurance, financial statements | none. It is free software under Apache-2.0, without warranty |
| What if the maintainer stops? | you keep your copy. Code, history and the way to build it are public. There is no licence key and no server it needs |
| SOC 2, ISO 27001, PCI DSS, HITRUST, FedRAMP | not applicable: no service is run and no data of yours is held |
| Subcontractors with access to your data | none |
| Background checks, training of staff | no staff. No formal training |

## Data

| | |
|---|---|
| Which of our data do you hold? | none |
| Does it send telemetry? | no ([PRIVACY.md](PRIVACY.md), with a known gap in versions up to 0.6.1) |
| Where is our data processed? | in your CI, or on your machine |
| Encryption in transit | HTTPS to the API of the platform that has your code, certificates checked. A model on the same machine is reached over plain HTTP |
| Encryption at rest | your storage does that. EmissionGate writes ordinary files |
| Deletion when we stop | delete the workflow, the artefacts and your archive |
| Backups | nothing to back up but the evidence you want to keep |

## Access

| | |
|---|---|
| Accounts and passwords | none of its own. It uses the job's GitHub token, which ends with the job. GitLab and Bitbucket have none that can write a comment, so there you make one for the project, with an end date ([how](../PIPELINES.md#3-the-token)). If your policy names teams, you give it a second, short-lived one that can read their members |
| Single sign-on, multi-factor | yours, on the platform that has your code |
| Least privilege | the job that reads code has no token; the other can write comments and checks, and not code. [Elsewhere](../PIPELINES.md) there is one job, with a token, and it runs no code |
| Who can accept an increase? | people with write access, or on Azure DevOps and Bitbucket the accounts that your policy names; your policy can name people and teams, and ask for more than the author |
| Audit log | a chained, append-only ledger of each run ([EVIDENCE.md](../EVIDENCE.md)), and GitHub's own |
| Log format | JSON, one object per line, for any log system ([how](../EVIDENCE.md#send-it-to-a-log-system)) |

## Development

| | |
|---|---|
| Secure development framework | self-assessed against [NIST SSDF 1.1](SSDF.md) |
| Code review | automated checks and AI reviews. No second person reviews |
| Penetration test | none yet |
| Is AI used to write the code? | yes, nearly all of it. The maintainer approves what is merged |
| Open-source components | [THIRD_PARTY.md](../../THIRD_PARTY.md); SBOM with every release |
| Copyleft in it | OpenTofu and the AWS provider (MPL-2.0), some Go modules in them (MPL-2.0), git and Debian packages (GPL and others) in the image; `pycountry` (LGPL-2.1) and `certifi` (MPL-2.0) among the Python packages. All unchanged; source code is published |
| Signed releases, provenance | yes ([SECURITY.md](../../SECURITY.md#verifying-a-release)) |

## Vulnerabilities and incidents

| | |
|---|---|
| How do we report one? | privately, through GitHub ([SECURITY.md](../../SECURITY.md)) |
| Time to fix | targets: 7 days for a critical one, 30 for a high one ([policy](VULNERABILITY_MANAGEMENT.md)) |
| How are we told? | GitHub security advisories, and releases |
| Known incidents up to now | none |

## Operation

| | |
|---|---|
| What does it need? | a runner with Docker, or Python 3.12 or 3.13. [Supported platforms](../adr/0021-support-matrix-and-compatibility.md) |
| Can it run without internet access? | yes: mirror the image, and allow only your GitHub |
| What happens when it fails? | the check fails, and merging waits if you made the check required. Nothing in your infrastructure depends on it |
| How do we remove it? | delete the workflow, and the check from your branch rules |
| Can it harm our infrastructure? | it cannot change any: no credentials, no `apply` |
