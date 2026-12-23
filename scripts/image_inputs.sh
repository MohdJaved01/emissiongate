#!/usr/bin/env bash
# SHA-256 over everything the image is built from: the Dockerfile and what .dockerignore lets in.
# image.lock names a published image together with this value, so the Action uses that image only when it
# was built from the same files as the commit a workflow pins (ADR-0035).
set -euo pipefail
cd "$(dirname "$0")/.."
{
  printf '%s\n' Dockerfile .dockerignore
  sed -n 's/^!//p' .dockerignore | while read -r path; do
    find "${path%/}" -type f ! -path '*/__pycache__/*' ! -path '*.egg-info/*'
  done
} | LC_ALL=C sort | tr '\n' '\0' | xargs -0 sha256sum --text | sha256sum | cut -c1-64
