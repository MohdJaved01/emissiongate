# Security policy

EmissionGate is a pre-1.0 project. **It is a demo, not for production use**, until
the 1.0 exit criteria in [docs/ENTERPRISE_READINESS.md](docs/ENTERPRISE_READINESS.md) are met. The PR
gate in particular reads code from pull requests; see [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) for
what it defends against today and what is still open.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

- Use GitHub's private vulnerability reporting: the **Security** tab of this repository →
  **Report a vulnerability**. This opens a draft security advisory visible only to maintainers.
- Include the affected version or commit, how to reproduce it, and the impact you expect.
- Do not include real credentials, customer data or personal data. Synthetic reproductions are best.

## What to expect

| Step | Target |
|---|---|
| Acknowledge the report | 3 working days |
| First assessment (accepted, needs info, or not a vulnerability) | 10 working days |
| Fix released for a critical issue | 7 days after assessment |
| Fix released for a high issue | 30 days after assessment |

Fixes are developed in a private fork or the draft advisory, released, and then disclosed in a GitHub
security advisory, with a CVE where one applies. Reporters are credited unless they ask not to be.

## Supported versions

| Version | Supported |
|---|---|
| `main` | yes — fixes land here first |
| [0.7.x](https://github.com/MohdJaved01/emissiongate/releases), 0.6.x | yes |
| older | no |

The latest minor release and the one before it receive security fixes. Two exceptions. A wrong figure for a branch that is behind its target ([changelog](CHANGELOG.md#071), under Security) is fixed in 0.7.1 only: with an older
version, bring a branch up to date before you trust its figure, or update. And that a pull request which rewrites its evaluate workflow is always refused ([changelog](CHANGELOG.md#070), under Security) is fixed in 0.7.0 only.
With 0.6.x, make `EmissionGate / carbon` a required check, or update.

## What we do ourselves

Our code, the packages we lock, every commit and the image are scanned for known weaknesses, each week and before anything is published. A high or critical vulnerability in the image that has a fix stops the release, unless it is
listed with a reason and a last day in [accepted-vulnerabilities.json](.github/accepted-vulnerabilities.json). How it works, and what we do when something has happened: [MAINTAINING.md](docs/MAINTAINING.md).

## Verifying a release

The image, the wheel and the sdist were built by this repository's workflows from a commit on `main`, and each has
a signed statement that says so and that anyone can check ([ADR-0035](docs/adr/0035-release-pipeline.md)). You need the
[GitHub CLI](https://cli.github.com), signed in. The release notes name the image by digest.

```bash
# the image: where it was built, and by what
gh attestation verify oci://ghcr.io/mohdjaved01/emissiongate@sha256:DIGEST --repo MohdJaved01/emissiongate \
  --signer-workflow MohdJaved01/emissiongate/.github/workflows/image.yml --source-ref refs/heads/main

# the same with cosign, without a GitHub account
cosign verify ghcr.io/mohdjaved01/emissiongate@sha256:DIGEST \
  --certificate-identity https://github.com/MohdJaved01/emissiongate/.github/workflows/image.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

# the wheel and the sdist, after downloading them from the release
gh attestation verify emissiongate-0.7.1-py3-none-any.whl --repo MohdJaved01/emissiongate \
  --signer-workflow MohdJaved01/emissiongate/.github/workflows/release.yml
sha256sum --check --ignore-missing SHA256SUMS

# the release itself: its tag, its commit and every file in it (GitHub's own signature)
gh release verify v0.7.1 --repo MohdJaved01/emissiongate
```

The files `image-amd64.cdx.json` and `image-arm64.cdx.json` in a release list what is in the image (CycloneDX). They are
copies of statements signed for the image; the release workflow checked them, and `SHA256SUMS` covers them.
The signature proves where a file came from. It does not say that the software has no flaws.

## Scope

In scope: the `emissiongate` package, the reference workflows in this repository and in `estate-repo/`,
and the release artefacts once they exist. Out of scope: the synthetic demo estate's content, third-party
dependencies (report those upstream; tell us if EmissionGate's use of them is affected), and social
engineering.
