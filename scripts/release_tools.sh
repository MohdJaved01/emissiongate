#!/usr/bin/env bash
# Download cosign and syft into DIR, each checked by SHA-256. Usage: scripts/release_tools.sh DIR
set -euo pipefail
dir="${1:?usage: $0 DIR}"
cosign=3.1.7
syft=1.58.0
case "$(uname -m)" in
  x86_64)
    arch=amd64
    cosign_sha=51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe
    syft_sha=8bf6b1b9f1cd0b9eaca595f8f4b45f5d2815850a5b0f78d31fac0023772d24e8 ;;
  aarch64)
    arch=arm64
    cosign_sha=c84ae4e7cf6e53144927a255cc74f160d737d916332d2e78eec681ec33b90977
    syft_sha=3d9c44f7ce58599d3bd81461dfec1db79d0df5590485376831b079896448b1e2 ;;
  *) echo "no tools for $(uname -m)" >&2; exit 1 ;;
esac
mkdir -p "$dir"
curl -sSfL --retry 3 -o "$dir/cosign" \
  "https://github.com/sigstore/cosign/releases/download/v$cosign/cosign-linux-$arch"
curl -sSfL --retry 3 -o "$dir/syft.tgz" \
  "https://github.com/anchore/syft/releases/download/v$syft/syft_${syft}_linux_$arch.tar.gz"
printf '%s  %s\n' "$cosign_sha" "$dir/cosign" "$syft_sha" "$dir/syft.tgz" | sha256sum --check --quiet
tar -xzf "$dir/syft.tgz" -C "$dir" syft
chmod 0755 "$dir/cosign" "$dir/syft"
