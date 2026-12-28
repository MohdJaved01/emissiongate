#!/usr/bin/env bash
# Prove that the image runs with every restriction on (ADR-0028). Needs docker and git; run on the host.
#
#   scripts/check_image.sh IMAGE
#
# It probes the restrictions from inside (no network, read-only root, no capabilities, no new
# privileges, non-root), and probes an unrestricted container too, where they must be reported
# missing. Then it runs the offline demo and the gate, and the gate as documented in the Dockerfile:
# a checkout owned by someone else, mounted read-only, and an output directory on the host.
set -euo pipefail
image="${1:?usage: $0 IMAGE}"
scripts="$(cd "$(dirname "$0")" && pwd)"
fail() { echo "check_image.sh: $*" >&2; exit 1; }
locked=(--rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges
  --pids-limit 512 --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777)

# One line per missing restriction. The unrestricted container must print all four.
restrictions='
  [ "$(ls /sys/class/net)" = lo ] || echo "MISSING no network"
  ! touch /work/probe 2>/dev/null || echo "MISSING read-only root"
  [ "$(grep -cE "^Cap(Inh|Prm|Eff|Bnd|Amb):.0+$" /proc/self/status)" = 5 ] || echo "MISSING no capabilities"
  grep -qE "^NoNewPrivs:.1$" /proc/self/status || echo "MISSING no new privileges"
  echo probed
'
echo "== restrictions"
missing="$(docker run "${locked[@]}" --entrypoint bash "$image" -uc "$restrictions")"
[ "$missing" = probed ] || fail "$missing"
missing="$(docker run --rm --entrypoint bash "$image" -uc "$restrictions")"
[ "$(grep -c MISSING <<< "$missing")" = 4 ] || fail "the probe is blind: it saw only: $missing"

echo "== contents"
docker run "${locked[@]}" --entrypoint bash "$image" -euc '
  fail() { echo "check_image.sh: $*" >&2; exit 1; }
  [ "$(id -u):$(id -g)" = 65532:65532 ] || fail "runs as $(id)"
  for python in /opt/venv/bin/python /usr/local/bin/python; do
    "$python" -Ic "import sys, importlib.util as u; sys.exit(any(map(u.find_spec, (\"pip\", \"ensurepip\"))))" \
      || fail "$python can still install packages"
  done
  for licence in /usr/share/doc/opentofu/LICENSE /usr/share/doc/git/copyright \
    /usr/share/doc/emissiongate/go-notices.txt /usr/local/lib/python3.13/LICENSE.txt \
    "$(find /opt/tofu-providers -name LICENSE)"; do
    [ -s "$licence" ] || fail "a licence is missing: $licence"
  done
  tofu version
  git --version
'
docker run "${locked[@]}" "$image" --help > /dev/null

echo "== demo and gate"
docker run "${locked[@]}" --tmpfs /work:rw,noexec,nosuid,nodev,uid=65532,gid=65532,mode=0755 \
  -v "$scripts:/scripts:ro" --entrypoint bash "$image" /scripts/check_wheel.sh

echo "== as documented: a read-only checkout and an output directory on the host"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/estate" "$tmp/out"
chmod 0755 "$tmp" "$tmp/estate"
as_me=(--user "$(id -u):$(id -g)" -v "$tmp/out:/work")
docker run "${locked[@]}" "${as_me[@]}" "$image" estate --seed 42 > /dev/null
cp "$tmp"/out/.estate/*.tf "$tmp/estate/"
estate() { git -C "$tmp/estate" -c user.name=image -c user.email=image@example.invalid "$@"; }
estate init -q -b main && estate add -A && estate commit -q -m base && estate checkout -q -b pr
sed -i -E 's/^( *(min_size|max_size|desired_capacity) *= *).*/\110/' "$tmp/estate/legacy_worker.tf"
estate commit -q -a -m "scale out"
gate=(gate --ci --estate-dir /estate --base main --head pr)
expect() {  # the captured output of a gate run, which is shown when the result is wrong
  grep -q "gate status: $2" <<< "$1" || { echo "$1" | tail -40 >&2; fail "$3"; }
}
out="$(docker run "${locked[@]}" "${as_me[@]}" -v "$tmp/estate:/estate:ro" "$image" "${gate[@]}" 2>&1 || true)"
expect "$out" pass_with_warning "the documented command gave the wrong result"
[ -s "$(find "$tmp/out/runs" -name evaluation.json)" ] || fail "no evaluation reached the host"
# The image's own user, a checkout another user owns, and neither telemetry nor prices: assumed
# utilisation puts the same change over the acknowledgement threshold, and the cost is unknown.
out="$(docker run "${locked[@]}" --tmpfs /work:rw,noexec,nosuid,nodev,uid=65532,gid=65532,mode=0755 \
  -v "$tmp/estate:/estate:ro" "$image" "${gate[@]}" 2>&1 || true)"
expect "$out" ack_required "the image's user cannot evaluate a mounted checkout"
grep -q "cost unknown" <<< "$out" || fail "the comment does not say that the cost is unknown"
echo "both users evaluated a read-only checkout from the host"
docker image inspect "$image" --format '{{.Architecture}}: {{.Size}} bytes'
