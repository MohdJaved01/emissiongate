#!/usr/bin/env bash
# Refuse a release whose parts do not agree. Usage: scripts/release_check.sh vX.Y.Z [NOTES_FILE]
# Writes the version's section of CHANGELOG.md to NOTES_FILE and prints the image to release.
set -euo pipefail
cd "$(dirname "$0")/.."
fail() { echo "release_check.sh: $*" >&2; exit 1; }
tag="${1:?usage: $0 vX.Y.Z [NOTES_FILE]}"
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "$tag is not a version tag"
version="${tag#v}"
grep -qx "version = \"$version\"" pyproject.toml || fail "pyproject.toml is not at $version"
grep -qx "__version__ = \"$version\"" src/emissiongate/__init__.py || fail "__init__.py is not at $version"
notes="$(awk -v v="## [$version]" 'index($0, v) == 1 {on = 1; next} /^## / {on = 0} on' CHANGELOG.md)"
[ -n "${notes//[[:space:]]/}" ] || fail "CHANGELOG.md has no section for $version"
! grep -q '^## \[Unreleased\]' CHANGELOG.md || fail "CHANGELOG.md has changes that are in no version yet"
[ -z "${2:-}" ] || printf '%s\n' "$notes" > "$2"
[ "$(sed -n 's/^inputs //p' image.lock)" = "$(scripts/image_inputs.sh)" ] \
  || fail "image.lock is not for this commit's files: run the image workflow on main first"
image="$(sed -n 's/^image //p' image.lock)"
[[ "$image" =~ ^ghcr\.io/[a-z0-9./_-]+@sha256:[0-9a-f]{64}$ ]] || fail "image.lock names no image by digest"
echo "$image"
