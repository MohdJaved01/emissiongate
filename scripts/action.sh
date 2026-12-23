#!/usr/bin/env bash
# What the GitHub Action runs (action.yml, ADR-0030). Linux, with Docker.
#
#   action.sh evaluate       plan the pull request and write the evaluation: no token, no network
#   action.sh publish        comment and set the check: the token, and GitHub's API only
#   action.sh check-egress   prove the publish network's restriction; no token needed (CI)
#
# Settings come from the environment, set by action.yml. Everything the container writes is untrusted
# until collect.sh has copied it, and nothing it prints becomes an output unless it matches a pattern.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="${RUNNER_TEMP:?}/emissiongate"
fail() { echo "::error title=EmissionGate::$*" >&2; exit 1; }
need() { [[ "${!1:-}" =~ ^($2)$ ]] || fail "$3"; }

locked=(--rm --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 512
  --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777 --user "$(id -u):$(id -g)")

image() {  # the image to run: the pinned one, or one built from this commit
  if [ -n "${IMAGE:-}" ]; then
    [[ "$IMAGE" =~ @sha256:[0-9a-f]{64}$ || "$IMAGE" == emissiongate:ci ]] \
      || fail "image must be pinned by digest (name@sha256:…)"
    echo "$IMAGE"
    return
  fi
  docker build --quiet --tag emissiongate:action "$here/.." > /dev/null || fail "the image did not build"
  echo emissiongate:action
}

fresh() { rm -rf "$1"; mkdir -p "$1"; }

report() {  # $1: image, $2: the container's /work, $3: evidence directory for upload
  "$here/collect.sh" "$2/runs" "$3"
  echo "evidence-path=$3" >> "${GITHUB_OUTPUT:-/dev/null}"
  local result comment
  result="$(find "$3" -mindepth 2 -maxdepth 2 -name gate_result.json)"
  comment="$(find "$3" -mindepth 2 -maxdepth 2 -name comment.md -size -1024k)"
  [ -n "$comment" ] && cat "$comment" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  if [ -z "$result" ]; then
    echo "status=refused" >> "${GITHUB_OUTPUT:-/dev/null}"
    return
  fi
  docker run "${locked[@]}" --network none -v "$(dirname "$result"):/in:ro" "$1" \
    gate-outputs --result /in/gate_result.json \
    | grep -xE 'status=[a-z_]+|net_kg_co2e_yr=-?[0-9]+\.[0-9]|net_kg_co2e_yr=|coverage=[0-9]+/[0-9]+' \
    | tee -a "${GITHUB_OUTPUT:-/dev/null}"
}

evaluate() {
  [ -z "${GITHUB_TOKEN:-}" ] || fail "evaluate plans untrusted code and must not be given a token"
  need BASE_SHA '[0-9a-f]{40}' "base-sha must be a full commit SHA"
  need HEAD_SHA '[0-9a-f]{40}' "head-sha must be a full commit SHA"
  need PR_NUMBER '[1-9][0-9]*' "pr-number is missing: run evaluate on pull_request"
  need EG_DATA_ORIGIN 'synthetic|customer' "data-origin must be synthetic or customer"
  local estate telemetry=() img
  estate="$(realpath -e "${TARGET:?}")"
  [ -d "$estate/.git" ] || fail "path must be the root of the pull request's checkout"
  if [ -n "${TELEMETRY:-}" ]; then
    local data
    data="$(realpath -e "$TELEMETRY")"
    [[ "$data/" != "$estate/"* ]] || fail "telemetry must be outside the pull request's checkout"
    telemetry=(-v "$data:/data:ro" -e EG_DATA_DIR=/data)
  fi
  img="$(image)"
  fresh "$work/out"
  docker run "${locked[@]}" --network none -v "$estate:/estate:ro" -v "$work/out:/work" \
    ${telemetry[@]+"${telemetry[@]}"} -e EG_DATA_ORIGIN -e EG_COUNTRY_ISO -e GITHUB_ACTIONS=true "$img" \
    gate --ci --config-from-base --estate-dir /estate --base "$BASE_SHA" --head "$HEAD_SHA" \
    --pr "$PR_NUMBER" --repo "${GITHUB_REPOSITORY:?}"
  fresh "$work/evidence"
  report "$img" "$work/out" "$work/evidence"
}

# --- publish: a network that reaches api.github.com:443 and nothing else -------------------------------
NET=emissiongate-publish
BRIDGE=eg-publish0
rules=()
rule() {  # insert a rule and remember it, so exactly these are removed again
  sudo iptables -w -I "$@"
  rules+=("$*")
}
closed() {
  local r
  for r in ${rules[@]+"${rules[@]}"}; do
    # shellcheck disable=SC2086  # each rule is a list of words, written below
    sudo iptables -w -D $r || true
  done
  docker network rm "$NET" > /dev/null 2>&1 || true
}
restricted_network() {
  local ip addresses
  addresses="$(getent ahostsv4 api.github.com | awk '{print $1}' | sort -u)"
  [ -n "$addresses" ] || fail "api.github.com does not resolve"
  trap closed EXIT
  docker network rm "$NET" > /dev/null 2>&1 || true
  docker network create --driver bridge --ipv6=false \
    --opt "com.docker.network.bridge.name=$BRIDGE" "$NET" > /dev/null
  # Inserted at the top, so the last one is matched first: allow the API, refuse the rest.
  rule DOCKER-USER -i "$BRIDGE" -j REJECT
  rule INPUT -i "$BRIDGE" -j REJECT  # the runner's own services
  network=(--network "$NET" --dns 127.0.0.1)  # no resolver: names come from --add-host only
  for ip in $addresses; do
    [[ "$ip" =~ ^[0-9.]+$ ]] || fail "unexpected address $ip"
    rule DOCKER-USER -i "$BRIDGE" -d "$ip" -p tcp --dport 443 -j ACCEPT
    network+=(--add-host "api.github.com:$ip")
  done
}
probe() {  # $1: image. Runs without the token, before anything that has it.
  docker run "${locked[@]}" "${network[@]}" --entrypoint python "$1" -I -c '
import socket, sys

def opens(host, port):
    try:
        socket.create_connection((host, port), timeout=4).close()
        return True
    except OSError:
        return False

def resolves(name):
    try:
        socket.getaddrinfo(name, 443)
        return True
    except OSError:
        return False

gateway = open("/proc/net/route").read().split("\n")[1].split()[2]
gateway = ".".join(str(b) for b in bytes.fromhex(gateway)[::-1])
wrong = []
if not opens("api.github.com", 443):
    wrong.append("GitHub API is not reachable")
for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53), ("169.254.169.254", 80), ("168.63.129.16", 80), (gateway, 22)):
    if opens(host, port):
        wrong.append(f"{host}:{port} is reachable")
if opens("api.github.com", 80):
    wrong.append("port 80 is open")
for name in ("github.com", "example.com", "x.api.github.com"):
    if resolves(name):
        wrong.append(f"{name} resolves")
print("egress:", "; ".join(wrong) or "only api.github.com:443")
sys.exit(bool(wrong))
' || fail "the publish network is not restricted to the GitHub API"
}

publish() {
  need HEAD_SHA '[0-9a-f]{40}' "head-sha must be a full commit SHA: run publish on workflow_run"
  need EG_DATA_ORIGIN 'synthetic|customer' "data-origin must be synthetic or customer"
  need RESTRICT_EGRESS 'true|false' "restrict-egress must be true or false"
  [ -n "${GITHUB_TOKEN:-}" ] || fail "publish needs github-token"
  [ -n "${BASE_BRANCH:-}" ] || fail "base-branch is missing"
  local trusted img code=0
  trusted="$(realpath -e "${TARGET:?}")"
  img="$(image)"
  mkdir -p "$work/evaluation"
  fresh "$work/out"
  network=()
  if [ "$RESTRICT_EGRESS" = true ]; then
    restricted_network
    probe "$img"
  fi
  docker run "${locked[@]}" ${network[@]+"${network[@]}"} -v "$trusted:/estate:ro" \
    -v "$work/evaluation:/evaluation:ro" -v "$work/out:/work" \
    -e GITHUB_TOKEN -e EG_DATA_ORIGIN -e GITHUB_ACTIONS=true "$img" \
    gate-publish --evaluation /evaluation --repo "${GITHUB_REPOSITORY:?}" --head-sha "$HEAD_SHA" \
    --base-branch "$BASE_BRANCH" --config-repo /estate || code=$?
  fresh "$work/evidence"
  report "$img" "$work/out" "$work/evidence"
  return "$code"
}

case "${1:-}" in
  evaluate) evaluate ;;
  publish) publish ;;
  check-egress)
    img="$(image)"
    restricted_network
    probe "$img"
    # The probe must be able to fail: the default network is not restricted.
    network=()
    if (probe "$img") 2> /dev/null; then fail "the egress probe is blind"; fi
    ;;
  *) fail "command must be evaluate or publish" ;;
esac
