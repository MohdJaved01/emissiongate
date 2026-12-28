#!/usr/bin/env bash
# Download scanners into DIR, each checked by SHA-256. Usage: scripts/scan_tools.sh DIR TOOL...
# TOOL: gitleaks | osv-scanner | grype. Linux only; gitleaks and osv-scanner on x86_64 only.
set -euo pipefail
dir="${1:?usage: $0 DIR TOOL...}"
shift
gitleaks=8.30.1
osv_scanner=2.8.1
grype=0.124.0
mkdir -p "$dir"
machine="$(uname -m)"
get() { # URL SHA256 FILE
  curl -sSfL --retry 3 -o "$dir/$3" "$1"
  echo "$2  $dir/$3" | sha256sum --check --quiet
}
for tool in "$@"; do
  case "$tool-$machine" in
    gitleaks-x86_64)
      get "https://github.com/gitleaks/gitleaks/releases/download/v$gitleaks/gitleaks_${gitleaks}_linux_x64.tar.gz" \
        551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb gitleaks.tgz
      tar -xzf "$dir/gitleaks.tgz" -C "$dir" gitleaks ;;
    osv-scanner-x86_64)
      get "https://github.com/google/osv-scanner/releases/download/v$osv_scanner/osv-scanner_linux_amd64" \
        57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f osv-scanner ;;
    grype-x86_64)
      get "https://github.com/anchore/grype/releases/download/v$grype/grype_${grype}_linux_amd64.tar.gz" \
        eac3d7bfde660dcf286c32da3e470e1dd957fe5fe31bf4b32967587b35fb28fe grype.tgz
      tar -xzf "$dir/grype.tgz" -C "$dir" grype ;;
    grype-aarch64)
      get "https://github.com/anchore/grype/releases/download/v$grype/grype_${grype}_linux_arm64.tar.gz" \
        aa47fcf12b17facbb55c7d620ce2eb819e2bc4a2fd3f1b5a67c416532cb5f145 grype.tgz
      tar -xzf "$dir/grype.tgz" -C "$dir" grype ;;
    *) echo "scan_tools.sh: no $tool for $machine" >&2; exit 1 ;;
  esac
  chmod 0755 "$dir/$tool"
done
