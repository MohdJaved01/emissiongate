#!/usr/bin/env bash
# Prove that the image runs with every restriction on (ADR-0028). Needs docker; run on the host.
#
#   scripts/check_image.sh IMAGE
#
# No network, a read-only root filesystem, no capabilities, no new privileges and a non-root user.
# Under those it runs scripts/check_wheel.sh: the offline demo, then the gate.
set -euo pipefail
image="${1:?usage: $0 IMAGE}"
scripts="$(cd "$(dirname "$0")" && pwd)"
locked=(--rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges
  --pids-limit 512 --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777)

echo "== contents"
docker run "${locked[@]}" --entrypoint bash "$image" -euc '
  fail() { echo "check_image.sh: $*" >&2; exit 1; }
  [ "$(id -u):$(id -g)" = 65532:65532 ] || fail "runs as $(id)"
  for python in /opt/venv/bin/python /usr/local/bin/python; do
    "$python" -Ic "import sys, importlib.util as u; sys.exit(u.find_spec(\"pip\") is not None)" \
      || fail "$python can still install packages"
  done
  for dir in / /usr/local/bin /opt/venv /opt/tofu-providers /etc /work; do
    ! touch "$dir/probe" 2>/dev/null || fail "$dir is writable"
  done
  ! timeout 5 bash -c "exec 3<>/dev/tcp/1.1.1.1/443" 2>/dev/null || fail "it has a network"
  grep -q "^CapEff:.0*$" /proc/self/status || fail "it has capabilities"
  [ -s /usr/share/doc/opentofu/LICENSE ] || fail "the OpenTofu licence is missing"
  tofu version
  git --version
'
docker run "${locked[@]}" "$image" --help > /dev/null

echo "== demo and gate"
docker run "${locked[@]}" --tmpfs /work:rw,noexec,nosuid,nodev,uid=65532,gid=65532,mode=0755 \
  -v "$scripts:/scripts:ro" --entrypoint bash "$image" /scripts/check_wheel.sh
docker image inspect "$image" --format '{{.Architecture}}: {{.Size}} bytes'
