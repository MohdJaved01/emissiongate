# Self-assessment against NIST SSDF (SP 800-218)

Against [version 1.1](https://csrc.nist.gov/pubs/sp/800/218/final) of February 2022, the last final version on 28 December 2026. A [draft of version 1.2](https://csrc.nist.gov/pubs/sp/800/218/r1/ipd) from
December 2025 is not final yet.

**This is not an attestation.** Nobody has signed it, and it is not CISA's *Secure Software Development Attestation Form*, which a producer's officer signs. It is what the maintainer finds true of the
project, so that you can check it. The practice numbers are NIST's; the words are ours.

**yes**: done, and you can see it. **partly**: something is missing, and we say what. **no**: not done.

## Prepare the organization

| Task | In short | | Where to look, or what is missing |
|---|---|---|---|
| PO.1.1 | requirements for how we develop | yes | [AGENTS.md](../../AGENTS.md), [MAINTAINING.md](../MAINTAINING.md) |
| PO.1.2 | requirements for the software | yes | 15 rules in [AGENTS.md](../../AGENTS.md#non-negotiable-invariants), [THREAT_MODEL.md](../THREAT_MODEL.md) |
| PO.1.3 | requirements for suppliers | partly | there are no contracts with authors of free software. We set the terms on our side: exact versions, hashes, allowed licences |
| PO.2.1 | roles | partly | [GOVERNANCE.md](../../GOVERNANCE.md); one person has all of them |
| PO.2.2 | training | no | no formal training |
| PO.2.3 | commitment of those in charge | yes | the owner is the maintainer; [ENTERPRISE_READINESS.md](../ENTERPRISE_READINESS.md) |
| PO.3.1 | which tools | yes | locked and listed: `requirements/`, `Dockerfile`, workflows |
| PO.3.2 | tools run securely | partly | what we ship and what scans it is pinned by hash or commit, and workflows can only read unless a job needs more. The test job installs the newest OpenTofu and two Debian packages |
| PO.3.3 | tools leave records | yes | logs of every run, signed provenance, SBOM |
| PO.4.1 | criteria for security checks | yes | the checks a merge needs: [ADR-0057](../adr/0057-rules-for-main-and-release-tags.md) |
| PO.4.2 | the information for that is collected | yes | results on every pull request; accepted findings are in the repository |
| PO.5.1 | environments are separate | yes | builds, scans and publishing are separate jobs on fresh runners of GitHub; only the last can publish |
| PO.5.2 | developers' machines are hardened | partly | a personal computer that no organisation manages. Releases are not built on it |

## Protect the software

| Task | In short | | Where to look, or what is missing |
|---|---|---|---|
| PS.1.1 | code can be changed only by those who may | yes | nobody can push to `main`, the owner included; release tags cannot be moved: [ADR-0057](../adr/0057-rules-for-main-and-release-tags.md) |
| PS.2.1 | others can check integrity | yes | signatures, checksums and commands: [SECURITY.md](../../SECURITY.md#verifying-a-release) |
| PS.3.1 | releases are archived | partly | releases on GitHub cannot be changed. There is no second copy elsewhere |
| PS.3.2 | provenance of all components | yes | SBOM for each architecture, [notices](../../third_party/go-notices.txt), source code of copyleft parts |

## Produce well-secured software

| Task | In short | | Where to look, or what is missing |
|---|---|---|---|
| PW.1.1 | risk modelling | yes | [THREAT_MODEL.md](../THREAT_MODEL.md) |
| PW.1.2 | requirements and decisions are kept | yes | [decision records](../adr/README.md) |
| PW.1.3 | standard security features are used | yes | GitHub's identity and rights, short-lived tokens, Sigstore; no cryptography of our own |
| PW.2.1 | the design is reviewed by others, or by automated checks | partly | AI agents review it and tests hold it to the threat model. No independent person has |
| PW.4.1 | good components are chosen | yes | few, and well known: [THIRD_PARTY.md](../../THIRD_PARTY.md) |
| PW.4.2 | good components are made | yes | one deterministic core, used by everything that calculates |
| PW.4.4 | components are checked for as long as they are used | yes | hashes, weekly scans, a list of allowed licences |
| PW.5.1 | secure coding | yes | strict schemas for every input, escaping, no shell with data in it; Bandit's rules in the linter |
| PW.6.1 | build tools with security features | yes | Python, so nothing of ours is compiled; Python packages install only from hash-checked wheels |
| PW.6.2 | and they are configured | yes | the same |
| PW.7.1 | review or analysis is decided on | yes | [ADR-0055](../adr/0055-known-weaknesses-and-exceptions-that-end.md) |
| PW.7.2 | and done | partly | analysis on each change, AI reviews after each phase. No second person reads the code |
| PW.8.1 | tests of running code are decided on | yes | tests, fuzzing, a run of the built image |
| PW.8.2 | and done | partly | on every pull request, over 3,000 tests, which must run at least 80% of the lines. No penetration test yet |
| PW.9.1 | secure defaults | yes | what cannot be evaluated fails; no token where code is read; the model may only be on the same machine |
| PW.9.2 | and they are documented | yes | [CONFIGURATION.md](../CONFIGURATION.md) |

## Respond to vulnerabilities

| Task | In short | | Where to look, or what is missing |
|---|---|---|---|
| RV.1.1 | we look for reports | yes | private reports, weekly scans |
| RV.1.2 | we look for unknown ones | yes | fuzzing, static analysis |
| RV.1.3 | a policy | yes | [VULNERABILITY_MANAGEMENT.md](VULNERABILITY_MANAGEMENT.md) |
| RV.2.1 | each is analysed | yes | reasons in [accepted-vulnerabilities.json](../../.github/accepted-vulnerabilities.json) |
| RV.2.2 | and dealt with | partly | no outside report has come yet, so the process has not been tried in earnest |
| RV.3.1 | root causes | yes | the commit that fixes one says what the cause was |
| RV.3.2 | patterns over time | partly | the threat model grows with each finding; nobody evaluates it regularly |
| RV.3.3 | similar ones are looked for | yes | tests check the kind of mistake, not only the one case |
| RV.3.4 | the process is improved | yes | decision records |
