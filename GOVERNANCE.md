# Governance

## Ownership and steward

EmissionGate is owned and stewarded by its maintainer, **Mohd Javed** ([@MohdJaved01](https://github.com/MohdJaved01)),
as a personal project. The maintainer confirmed this on 19 Nov 2026. It started as a hackathon submission
(`docs/hackathon/`) and is published under the Apache License 2.0 (`LICENSE`, `NOTICE`).

## Decisions

- Design decisions are recorded as ADRs in `docs/adr/`. An ADR marked *proposed* changes nothing until the
  maintainer accepts it. A changed decision gets a new ADR that supersedes the old one; history is not edited.
- The non-negotiable invariants in `AGENTS.md` change only through an accepted ADR.
- The maintainer approves every merge to `main`. `.github/CODEOWNERS` lists who reviews which paths.

## Maintainers

| Who | Since | What |
|---|---|---|
| Mohd Javed ([@MohdJaved01](https://github.com/MohdJaved01)) | 2026 | everything: reviews, releases, vulnerability reports, conduct |

One person can be ill, busy or gone, and nobody else reviews their changes. Whoever depends on EmissionGate should know that, and
can always go on with their own copy: the code, its history and the way to build a release are public under Apache-2.0.
A second maintainer is welcome: someone who has contributed for a while, is invited by the maintainers and is added here through a
pull request. What changes then in the repository's rules is in [docs/MAINTAINING.md](docs/MAINTAINING.md#settings-of-the-repository).

## Contributions

Contributions are welcome through pull requests: [CONTRIBUTING.md](CONTRIBUTING.md). They are licensed under Apache-2.0, as section 5 of the
licence provides. Contributors keep their copyright, and sign off each commit to certify that they may contribute it (the Developer
Certificate of Origin, [ADR-0058](docs/adr/0058-contributors-sign-off-their-commits.md)). There is no contributor licence agreement, so nobody, the
maintainer included, can put others' contributions under another licence without asking them.

## Security

Report vulnerabilities privately as described in `SECURITY.md`, never in a public issue.

## Changes to this document

The maintainer may revise this document. If the project gains more maintainers or moves to a company or
foundation, this file records the new steward and how decisions are made.
