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
"$tools/grype" "$source" --quiet --output json --file "$tools/report.json"
python3 -I scripts/check_vulnerabilities.py "$tools/report.json" --today "$(date -u +%F)" \
  | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
