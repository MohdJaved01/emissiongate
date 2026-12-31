# Security overview

What runs where, what it can reach, what we defend against and what is still open. As of version 0.10.1 and 31 December 2026. In full: [threat model](../THREAT_MODEL.md),
[architecture](../ARCHITECTURE.md).

## What runs

The **gate** checks a pull request that changes Terraform or OpenTofu code. It runs in two jobs in your CI, so that the job that reads
untrusted code has no rights, and the job that has rights never runs it.

```mermaid
flowchart LR
  PR["Pull request<br/>untrusted"] --> E
  subgraph CI["Your CI runner"]
    E["Evaluate<br/>no token, no network<br/>reads the code or your plan"] -->|"figures, checked again"| P["Publish<br/>short-lived token<br/>never runs the code"]
    CFG["Policy, prices, telemetry<br/>from trusted places only"] --> E
    CFG --> P
  end
  P -->|"one comment, one check"| GH["GitHub's API<br/>your repository"]
  P --> EV["Evidence<br/>your artefacts, your archive"]
```

The **sweep** looks for waste in what already runs. It reads a plan, metrics and prices from files, and writes a report and drafts to files. A second command opens the drafts as pull requests, if the repository allows it and a person
approves. It can use a language model, on the same machine or at an endpoint that your policy names ([AI_GOVERNANCE.md](AI_GOVERNANCE.md)).

## What it can do

| It needs | It does not need, and cannot use |
|---|---|
| read access to the code of the pull request | AWS credentials. Our code has no AWS SDK. The image contains OpenTofu's AWS provider, which has one: it runs only to plan, with made-up keys, and in the Action without network |
| a GitHub token of the job: write checks and pull requests; read contents, actions and issues | the right to push. There is no code to merge or approve; GitHub's right to write pull requests would allow an approval if the setting *Allow GitHub Actions to create and approve pull requests* is on, so keep it off |
| the plan, if your pipeline makes it: treat it as a secret, because plans can hold passwords | `apply`, `destroy`, `import`, state: there is no code for it, and a test that no such command can start |

## What we defend against

| Danger | What stands against it |
|---|---|
| The code of a pull request runs, or reads secrets | every file is read before planning and only known constructs pass; planning runs in a sandbox, without network, token or credentials |
| It changes the rules it is judged by | in CI, policy, prices, factors and tools come only from the base commit, the job or your organisation's repository, never from the pull request |
| Somebody passes the check without a right to | a person with write access must accept, with a reason, on that very commit. On Azure DevOps and Bitbucket it must be an account that your policy names; for production not the author |
| Text in the code turns into links, mentions or markup in the comment | everything is escaped; the publish job builds the comment itself from checked values |
| A result is trusted that should not be | anything it cannot read or verify is "not evaluated" and fails, unless your policy says otherwise |
| Somebody changes the record later | a chained ledger, hashes of every file, and a way to make the result again ([EVIDENCE.md](../EVIDENCE.md)) |
| What you install is not what we built | below |

## Check what you run

Each release has signed statements of which workflow built it from which commit, a list of contents for each architecture (SBOM, CycloneDX) and checksums. The commands are in
[SECURITY.md](../../SECURITY.md#verifying-a-release). Pin the Action to a commit: it then uses the image whose digest is in that commit, or, if that does not fit the commit's files or cannot be downloaded, builds one from them. The source code of the copyleft parts is
published beside the image ([THIRD_PARTY.md](../../THIRD_PARTY.md)).

## Who has reviewed it

| Review | Result |
|---|---|
| Independent review or penetration test | **none yet.** One is required before 1.0 |
| Reviews by AI agents, in two roles (attacker, and rules of the project), after each phase | findings fixed. They are not independent: the same kind of tool wrote the code |
| Automatic scans of code, packages, secrets, licences and the image; fuzzing | on every change or weekly ([MAINTAINING.md](../MAINTAINING.md)); accepted findings are [public](../../.github/accepted-vulnerabilities.json), each with a reason and a last day |

## Still open

- One maintainer, so nobody else reviews changes.
- Outside of GitHub Actions the check is only as strong as the rule about who may change the pipeline's file ([PIPELINES.md](../PIPELINES.md#can-people-get-around-it)). The tokens for GitLab and Bitbucket can do more than the gate does.
- People with write access to your repository can create a check with the gate's name from a workflow of their own. Protect `.github/` with a ruleset, or let a GitHub App of your own report the check.
- Evidence is only as safe as the place where you keep it.
- The whole list: [residual risks](../THREAT_MODEL.md#residual-risks-and-assumptions).
