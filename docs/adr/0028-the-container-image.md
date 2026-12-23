# ADR-0028: The container image: pinned inputs, no network, no privileges

- Status: proposed (2026-12-23)
- Date: 2026-12-23
- Changes no invariant. It is how invariant 10 can be met by any runner that has containers.

## Context

ADR-0018 ships the gate as an image that customers run. Today a workflow assembles the engine on each
run: Python packages, the newest OpenTofu, an 800 MB provider, `bubblewrap`. That is slow, needs
network and `sudo`, and leaves OpenTofu unpinned. ADR-0025 also left two things to this image:
runners without `sudo`, and the publish job's egress.

## Decision

- **One image for `linux/amd64` and `linux/arm64`,** from a multi-stage `Dockerfile`.
- **Every download is pinned.**
  - The base image is pinned by digest.
  - OpenTofu and the AWS provider are pinned by SHA-256 for each architecture (`ADD --checksum`).
  - Python packages come from `requirements/` (ADR-0027).
  - Only `git` comes from Debian's signed repository, at its current version.
- **Base: `python:3.13-slim-trixie`.** The image recipe is MIT, Python is PSF-licensed and Debian's
  packages carry their own free licences. A distroless base is smaller, but it has no `git`, which the
  gate needs to read commits, and no shell, which the proof below uses.
- **The provider mirror is baked in, unpacked,** so tofu links to it instead of copying it on each run.
- **It is built to be run locked down:** user 65532, no `pip`, and only `/work` and `/tmp` written to. So
  `--network none --read-only --cap-drop ALL --security-opt no-new-privileges` all work.
- **CI proves it on both architectures.** `scripts/check_image.sh` checks those restrictions from
  inside, then runs the offline demo and the gate under them (`check_wheel.sh`, as for the wheel).
- **The build context is an allowlist,** so `.env`, runs and git history cannot reach a layer.

## Consequences

- An image version fixes the engine, factors, OpenTofu, provider and every Python package together.
- Security updates to the base, OpenTofu or the provider need a new image. The digests are updated by
  hand or by Dependabot, and reviewed.
- The image is large, mostly because of the AWS provider. Plan-JSON mode (E2) will not need the
  provider and could use a smaller one.
- Inside a container, `--network none` and a non-root user do what `scripts/sandbox.sh` does on a bare
  runner. The container shares the host's kernel in both cases.
- **Not done here:** pushing the image, its SBOM and provenance, and signing it. They come with the
  release pipeline, because they publish something and need a first version tag.
