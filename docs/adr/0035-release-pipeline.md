# ADR-0035: Releases: one tested image, signed by the workflow that built it

- Status: accepted (2026-12-23, under the maintainer's standing approval for E2)
- Date: 2026-12-23
- Builds on ADR-0021 (compatibility), ADR-0027 (locked dependencies), ADR-0028 (the image) and ADR-0030 (the Action)
- Changes no invariant

## Context

The Action built the image from its own commit on every run. That is safe, because the pinned commit fixes everything,
but it takes minutes and each user depends on five download sites. Publishing an image fixes that and raises
three questions: which image belongs to which commit, how a user knows where it came from, and what the
licences of its parts require.

## Decision

- **`image.lock` ties a commit to an image.** It holds the image's digest and a hash over every file the image is
  built from (`scripts/image_inputs.sh`: the Dockerfile and what `.dockerignore` lets in). The Action uses the
  published image only if the hash fits its own files, and builds otherwise. So pinning the Action's commit still
  pins the engine, and an outdated lock costs time, never correctness. The image carries
  the same hash as a label, set by the workflow that builds it; the Action and the release compare that too, because the two
  lines of `image.lock` are copied by hand. A tag is never used to find an image.
- **The image is built only from `main`, by hand,** in a workflow of its own. It pushes exactly the image that
  passed `check_image.sh`, for each architecture on its own hardware, with no rebuild in between.
- **No signing keys.** Provenance and the SBOM (CycloneDX, made by Syft) are signed attestations, and cosign signs
  the image. All use the workflow's own short-lived identity (invariant 13), so a check names the workflow file
  and the branch, not a key.
- **A release is a tag on `main` whose parts agree.** `release.yml` refuses a version that differs from the
  package's, a missing changelog section, an outdated `image.lock`, a commit whose CI has not passed, and an
  image that is private or was not built by `image.yml` from `main`. The wheel is built from the sdist.
- **Releases are immutable** (a repository setting), which protects the tag and the files. Tags are not signed with
  a personal key: that would be a long-lived secret on one laptop.
- **The changelog is written by hand,** for users. Commit messages here say why, for developers.
- **Source code goes with the image.** Each image has a second one, `…-sources`, pushed before it: every Debian source
  package at its exact version, OpenTofu's and the provider's source, and `THIRD_PARTY.md`. The image as a whole is not
  labelled with one licence. This is our reading of the GPL and the MPL, not legal advice; E8 has it reviewed.
- **PyPI is prepared but off** until the owner adds the trusted publisher.

## Consequences

- A release takes two pull requests, because a commit cannot contain the digest of an image that is built from it.
- Between releases, any change to the engine makes the Action build the image again. Users who pin a release do not see this.
- The registry's first package is private until the owner makes it public. The Action then builds the image instead.
- Two builds of one commit do not give the same digest: `git` comes from Debian at its current version. The
  attestation says which run made an image; it cannot be reproduced bit for bit.
- Whoever can write to `main` can publish an image, and whoever can push a `v*` tag can release from a commit of their
  own, without the checks. Today that is the owner alone. Rules for branches and tags and a second reviewer are E7.
