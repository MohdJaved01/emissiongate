# ADR-0057: Rules for `main` and for release tags, with one maintainer

- Status: accepted (2026-12-28, by the maintainer)
- Date: 2026-12-28
- Builds on ADR-0035 (releases)
- Changes no invariant

## Context

Anyone with write access could push to `main`, rewrite it, or release from a tag on any commit. That is one person today, so it is about that person's mistakes and about their account
being taken over. The usual rule, a second person approves, cannot be met: GitHub does not let people approve their own pull request, and there is no second maintainer.

## Decision

- **The rules are files** in `.github/rulesets/`, and a test keeps them in step with the workflows. GitHub reads them only when the owner imports them.
- **`main`:** changes come by pull request; every check of `ci.yml` and `security.yml` that runs on all pull requests must pass; CodeQL has no high finding; no force push, no deletion; merge commits only,
  because the history is evidence. **Nobody can bypass this,** the owner included. In an emergency the owner can switch the rule off, and GitHub's log shows it.
- **Release tags (`v*`)** are made by administrators only, and nobody can move or delete one.
- **No approval is required while there is one maintainer.** The files say zero, not one with a bypass, because a rule that is always bypassed protects nothing. It becomes one, with code owners, when a second
  maintainer joins.
- **Signed commits are not required.** `main` moves only by merge commits, and GitHub signs those. Signing the commits inside them needs a key on the maintainer's laptop, which ADR-0035 chose not
  to have for tags. It protects little here: whoever has the laptop has the key.
- **Jobs that need the network are not limited in where they connect.** The jobs that sign or publish download only what is pinned by hash or by commit. The source code of the
  copyleft parts comes by version, OpenTofu's and the provider's without a hash; the job that fetches it can only read. No job that runs a pull request's code has a secret or a token that can write.
  One job gives a secret to a program that *reads* a pull request: the optional Codex review, only when a maintainer adds its label, and only if the repository has an OpenAI key. It has none today. Tests, planning and the evaluate step have no network at all (ADR-0025), and the Action's publish step reaches one host (ADR-0030).

## Consequences

- The Scorecard's checks for reviews and for branch protection stay low until there is a second maintainer. We do not make up a reviewer to raise a number.
- The files protect nothing until they are imported.
- Whoever can write to a branch can still create a check with the gate's name there (THREAT_MODEL B5.12). That is about the repositories that use the gate, and stays open.
- Code that gets into a pinned action or package can still connect to anywhere from the jobs that publish. The pins, and a person who reads each update, are what stands against it.

## Alternatives

- **A third-party agent that limits connections on the runner** (such as harden-runner). It is one more privileged part from someone else in the jobs that hold the signing identity, and it reports what it sees to its
  maker.
- **Two accounts of one person** to approve. That is one person.
