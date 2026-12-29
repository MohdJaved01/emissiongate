#!/usr/bin/env bash
# Build the documentation site into a directory and check it (ADR-0064).
#
#   scripts/build_site.sh OUT_DIR
#
# Needs network once, for Mermaid, and .github/docs-requirements.txt installed. PYTHON names the Python that has it.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:?usage: build_site.sh OUT_DIR}"
python="${PYTHON:-python}"
# The diagrams. Version 11 is what the theme is made for.
mermaid=11.17.2
mermaid_sha512=57a2b70bc101744b0f1595d228c25eea9a50384371b87011afd1af1d7e21878ee501b84c443f6a7f8a042bb2e869143150b31af34feab798073bbdda0a578106
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -sSf -o "$tmp/mermaid.tgz" "https://registry.npmjs.org/mermaid/-/mermaid-$mermaid.tgz"
echo "$mermaid_sha512  $tmp/mermaid.tgz" | sha512sum --check --quiet
tar -xzf "$tmp/mermaid.tgz" -C "$tmp" package/dist/mermaid.min.js package/LICENSE

"$python" -m mkdocs build --strict --quiet --site-dir "$out"
cp "$tmp/package/dist/mermaid.min.js" "$out/assets/mermaid.min.js"
cp "$tmp/package/LICENSE" "$out/assets/mermaid.LICENSE.txt"
"$python" scripts/check_site.py "$out"
