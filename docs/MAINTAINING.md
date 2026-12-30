# Keeping the project secure

For maintainers. How to report a vulnerability and how to check a release: [SECURITY.md](../SECURITY.md). How to make a
release: [RELEASING.md](RELEASING.md). Why it works this way: [ADR-0055](adr/0055-known-weaknesses-and-exceptions-that-end.md),
[ADR-0056](adr/0056-licences-of-what-we-ship.md) and [ADR-0057](adr/0057-rules-for-main-and-release-tags.md).

## What looks for problems

| What | Looks at | When | If it finds something |
|---|---|---|---|
| CodeQL, ruff's security rules | our code and workflows | every pull request | ruff's fail the check. CodeQL's are under *Security → Code scanning*, and a new high one stops the merge. [What we leave as it is](#findings-of-codeql-that-stay) |
| OSV-Scanner | every locked Python package | every pull request, weekly | update the lock: `make lock UPGRADE=--upgrade` |
| Gitleaks, GitHub's push protection | every commit | every pull request, weekly | [a secret was committed](#a-secret-was-committed) |
| Grype | the image | before it is pushed; the published one weekly and on `main`, for both architectures | [a vulnerability in the image](#a-vulnerability-in-the-image) |
| `test_scans.py` | licences of the Python packages we ship | every pull request | choose another package, or change ADR-0056 |
| `test_notices.py` | the notices of the Go code in the image belong to the versions in the `Dockerfile` | every pull request | `python -I scripts/go_notices.py DIR`, with an empty `DIR`: downloads about 1 GB |
| `sign-off` | whether contributors signed off their commits | every pull request | they add it: [CONTRIBUTING.md](../CONTRIBUTING.md#sign-off-your-commits) |
| `test_fuzz.py` | the screen, the plan reader, the comment | every pull request; new examples weekly | fix it, and add the example with `@example` |
| `tool-versions` | tools pinned by hash in scripts and in the Dockerfile | weekly | it opens an issue: update version and hash together |
| Dependabot | Python packages, actions, the base image | weekly | review its pull request; nothing merges by itself |
| Scorecard | how the project is run | weekly, on `main` | the score is in the run's summary |

A failed weekly run sends an e-mail to whoever last changed its schedule. Have a look at *Actions → security* now and then all
the same: GitHub switches schedules off after 60 days without a commit.

## Settings of the repository

These are not in the code, so nothing here can prove them. Look at them at every release. Seen on 28 December 2026: all of them were as below, except the
last row, which only each maintainer can see.

| Setting | Value |
|---|---|
| Rulesets | the three files in [.github/rulesets](../.github/rulesets): *Settings → Rules → New ruleset → Import* |
| Dependabot alerts | on |
| Secret scanning and push protection | on |
| Private vulnerability reporting | on |
| Immutable releases | on |
| Pages | built by GitHub Actions, HTTPS enforced |
| Workflow permissions | read only; Actions may not approve pull requests |
| Actions | must be pinned to a full commit SHA |
| Maintainers' accounts | a passkey or an authenticator app, not SMS |

If a second maintainer joins, set `required_approving_review_count` to 1 and `require_code_owner_review` to `true` in `main.json`, and
import it again.

## Findings of CodeQL that stay

Dismiss one only if its reason is in this table, and say so in the comment.

| Finding | Where | Why it stays |
|---|---|---|
| `py/jinja2/autoescape-false` | `llm/calls.py` | It writes prompts, not pages. Escaping would change what the model reads. What may go into a prompt is limited by `llm/facts.py` (ADR-0051), and `test_prompt_injection.py` checks it |
| `py/overly-large-range` | `core/hclparse.py` | The range is meant: the reader refuses every control character except tab and line feed |
| `actions/untrusted-checkout/medium` | `codex-review.yml` | It has to read the pull request to review it. See [below](#the-codex-review) |

## A vulnerability in the image

The list of the same day can differ between tools: Go's own advisories have no severity, and Grype takes it from the NVD. The scan's list is the one that counts.

1. Is there a new version? Python: the lock. Debian: run the `image` workflow, which installs what is current. OpenTofu or the
   provider: version and hash in the `Dockerfile`. Then release.
2. If the newest version still has it, read what it needs to do harm. The Action runs OpenTofu with no network, with no credentials,
   on code that passed the screen, and a process that stops fails the check. The pre-commit hook that uses the image does not cut off the network.
3. Add it to [.github/accepted-vulnerabilities.json](../.github/accepted-vulnerabilities.json), in a pull request:
   - `contained`: it cannot do harm here, and the reason says why. At most 90 days.
   - `fix`: it can, and a fix is on its way. At most 30 days for a high one and 7 for a critical one, as [SECURITY.md](../SECURITY.md) promises.

When the date has passed, the scan fails again. To extend it, change both dates after looking at the reason again. A Python package has
its own file, [.github/accepted-python-vulnerabilities.toml](../.github/accepted-python-vulnerabilities.toml), which says what an entry needs. Nothing else is obeyed: a
`.gitleaksignore` or a `.grype.yaml` in the repository has no effect, and a test refuses it.

The secret scan reads every commit, so a made-up value that it takes for a secret stays found after the line is changed. If you are sure
that it is made up, change the line, and name the old commit, file, rule and line in
[security.yml](../.github/workflows/security.yml). That lets nothing else through. For a real one: [A secret was committed](#a-secret-was-committed).

## The documentation site

The workflow [docs.yml](../.github/workflows/docs.yml) builds it for every pull request and publishes it from `main` ([ADR-0064](adr/0064-a-documentation-site-and-examples.md)). To see it on your machine:

```bash
pip install --require-hashes --only-binary :all: -r .github/docs-requirements.txt   # in an environment of its own
scripts/build_site.sh /tmp/site && python -m http.server --directory /tmp/site
```

- A new page needs a place in `mkdocs.yml`, or a line under `exclude_docs`. A test says so.
- Mermaid is pinned in `scripts/build_site.sh`. The theme is made for version 11, so nobody proposes newer ones. Look for a newer 11 now and then.
- **By 5 May 2027** the theme gets no more security fixes. Move to its successor before.
- The job `quickstart` runs the commands of the quickstart, also once a week. If it fails and nothing changed here, look at the image and at the repository `emissiongate-example-minimal`.

## The example repositories

Their source is [examples/repositories](../examples/repositories). Change them only there, then write them again:

```bash
python scripts/build_example_repos.py /tmp/examples
```

`NAME/` is the default branch of `emissiongate-example-NAME`, and `NAME.pull-request/` has the files that its open pull request changes. `emissiongate-example-minimal` also has the branch `try-me`, with
the same files as its pull request, for the quickstart. Commit what differs, in a pull request there: it changes `.github/`, so its own check is red, as it should be.

## The Codex review

[codex-review.yml](../.github/workflows/codex-review.yml) runs only when a maintainer adds the label `codex-review`, and needs the secret `OPENAI_API_KEY`, which is not set. It is the one job that gives a secret to
a program that reads a pull request. If you set the key, give it a low spending limit, and read the pull request before you add the label.

## When something has happened

This part is about the project's security. When the check itself does not work: [RUNBOOKS.md](RUNBOOKS.md).

Write down the time of each step. Do not delete anything before you have a copy: runs, logs and tags are evidence.

### Someone reports a vulnerability

1. Acknowledge it within 3 working days, in the private report.
2. Reproduce it in the draft advisory's private fork. Is a released version affected? Which ones?
3. Write the test first, in `tests/security/`, and the fix. Add the threat to [THREAT_MODEL.md](THREAT_MODEL.md).
4. Release it for each supported version ([RELEASING.md](RELEASING.md)). The changelog says that it is a security fix, not how to use it.
5. Publish the advisory with the affected versions, and ask GitHub for a CVE there. Thank the reporter.

### A release is bad

A release and its tag cannot be changed, and must not be: people pin its commit.

1. Release the next version with the fix, or with the bad change taken out.
2. Publish an advisory that names the bad version. GitHub alerts only those who use the Action by a version; those who pin a commit,
   as we advise, learn of it from the next update they are offered, so the changelog must say it too.
3. Say so at the top of the bad release's notes, and in the changelog.
4. If the image is dangerous and not just wrong, delete that version of the package. Everyone who pins it then builds the image
   from source, or stops. That is a last resort.

### A secret was committed

1. Revoke it first, where it was made. Everything else can wait.
2. Look at what was done with it: the audit log of the service, and *Settings → Security log* on GitHub.
3. Remove it in a new commit. The history stays: a secret that was public is known, and rewriting does not change that.
4. This project needs no long-lived secret (invariant 13). Ask why there was one.

### An account, an action or a package was taken over

1. Stop it: *Settings → Actions → Disable actions*. Withdraw the account's sessions, tokens and keys, and its access.
2. What ran since? *Actions* lists every run. `image` and `release` are the two workflows that can publish; compare each published
   image and release with a run that you started.
3. `gh attestation verify` says which workflow, branch and commit made a file. Something that has no such statement is not ours.
4. For an action or a package: pin the last good version, make a new image, and go on with *A release is bad*.
