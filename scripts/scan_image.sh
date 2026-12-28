#!/usr/bin/env bash
# Refuse an image with a high or critical vulnerability that has a fix and is not accepted (ADR-0055).
# Usage: scripts/scan_image.sh SOURCE, as Grype names it: docker:NAME or registry:NAME@DIGEST
set -euo pipefail
cd "$(dirname "$0")/.."
source="${1:?usage: $0 SOURCE}"
tools="$(mktemp -d)"
trap 'rm -rf "$tools"' EXIT
export GRYPE_CHECK_FOR_APP_UPDATE=false GRYPE_DB_CACHE_DIR="$tools/db"
scripts/scan_tools.sh "$tools" grype
# Its own settings and directory: a .grype.yaml in the repository could leave things out, for ever.
echo "check-for-app-update: false" > "$tools/grype.yaml"
grype() {
  (cd "$tools" && ./grype "$1" --config "$tools/grype.yaml" --quiet --output json --file "$tools/$2")
}
judge() { python3 -I scripts/check_vulnerabilities.py "$@" --today "$(date -u +%F)"; }

# The scan can fail (negative control): a Go library with an old, high, fixed vulnerability.
echo '{"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1, "components": [{"type": "library",
  "name": "google.golang.org/grpc", "version": "v1.50.0", "purl": "pkg:golang/google.golang.org/grpc@v1.50.0"}]}' \
  > "$tools/planted.cdx.json"
echo '{"accepted": []}' > "$tools/nothing.json"
grype "sbom:$tools/planted.cdx.json" planted.json
code=0
judge "$tools/planted.json" --accepted "$tools/nothing.json" > "$tools/planted.txt" || code=$?
if [ "$code" != 1 ] || ! grep -q GHSA-m425-mq94-257g "$tools/planted.txt"; then
  cat "$tools/planted.txt" >&2
  echo "scan_image.sh: the planted vulnerability was not found" >&2
  exit 1
fi

grype "$source" report.json
judge "$tools/report.json" --distro debian \
  | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
