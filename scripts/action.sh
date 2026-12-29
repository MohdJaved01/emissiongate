#!/usr/bin/env bash
# What the GitHub Action runs (action.yml, ADR-0030). Linux, with Docker.
#
#   action.sh evaluate       plan the pull request, or read the plans given, and write the evaluation:
#                            no token, no network
#   action.sh publish        comment and set the check: the token, and GitHub's API only
#   action.sh evidence       check what publish left, before it is signed and stored: no token, no network
#   action.sh queries        write the CloudWatch queries for a plan: no token, no network
#   action.sh sweep          the sweep of the default branch, with a plan and measured loads: no token, no
#                            network
#   action.sh deliver        open the drafts of a sweep as pull requests: the token, and GitHub's API only
#   action.sh check-egress   prove the publish network's restriction; no token needed (CI)
#
# Settings come from the environment, set by action.yml. What the container writes is untrusted until
# collect.sh has copied it to the evidence directory, whose path is fixed in action.yml, never an
# output of this step. What it prints goes to the log with workflow commands switched off (`said`), and
# becomes an output only if it matches a pattern (`report`).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="${RUNNER_TEMP:?}/emissiongate"
evidence="$work/evidence"
fail() { echo "::error title=EmissionGate::$*" >&2; exit 1; }
need() { [[ "${!1:-}" =~ ^($2)$ ]] || fail "$3"; }

locked=(--rm --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 512
  --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777 --user "$(id -u):$(id -g)")

# The runner says which GitHub this is: github.com, NAME.ghe.com or a server (its API is under /api/v3).
api_url="${GITHUB_API_URL:-https://api.github.com}"
[[ "$api_url" =~ ^https://([A-Za-z0-9.-]+)(/api/v3)?$ ]] || fail "GITHUB_API_URL is not a GitHub API address"
API_HOST="${BASH_REMATCH[1]}"

image() {  # the image to run: the one asked for, the published one, or one built from this commit
  local lock="$here/../image.lock" label=io.github.mohdjaved01.emissiongate.inputs published inputs
  if [ -n "${IMAGE:-}" ] && [ "$IMAGE" != build ]; then
    [[ "$IMAGE" =~ @sha256:[0-9a-f]{64}$ || "$IMAGE" == emissiongate:ci ]] \
      || fail "image must be pinned by digest (name@sha256:…)"
    echo "$IMAGE"
    return
  fi
  # The published image, only if it was built from the same files as this commit (ADR-0035).
  inputs="$("$here/image_inputs.sh")" || fail "the files of this Action cannot be hashed"
  if [ -z "${IMAGE:-}" ] && [ "$(sed -n 's/^inputs //p' "$lock")" = "$inputs" ]; then
    published="$(sed -n 's/^image //p' "$lock")"
    [[ "$published" =~ ^[a-z0-9./_-]+@sha256:[0-9a-f]{64}$ ]] || fail "image.lock does not name an image by digest"
    # The image says itself what it was built from: the two lines of image.lock are written by hand.
    if docker pull --quiet "$published" > /dev/null \
      && [ "$(docker image inspect --format "{{index .Config.Labels \"$label\"}}" "$published")" = "$inputs" ]; then
      echo "$published"
      return
    fi
    echo "::notice title=EmissionGate::the published image cannot be used here, so it is built" >&2
  fi
  # The ID, not a tag: on a shared host another job could move a tag between two uses.
  docker build --quiet "$here/.." || fail "the image did not build"
}

fresh() { rm -rf "$1"; mkdir -p "$1"; }

said() {  # run a command whose output is untrusted: `::set-output::` and the like stay plain text
  local token code=0
  token="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
  echo "::stop-commands::$token"
  "$@" || code=$?
  echo "::$token::"
  return "$code"
}

report() {  # $1: image, $2: status when the run left no result
  "$here/collect.sh" "$work/out/runs" "$evidence"
  local result comment record reason status="$2"
  record="$(find "$evidence" -mindepth 2 -maxdepth 2 -name evidence.json)"
  result="$(find "$evidence" -mindepth 2 -maxdepth 2 -name gate_result.json)"
  comment="$(find "$evidence" -mindepth 2 -maxdepth 2 -name comment.md -size -1024k)"
  if [ -n "$comment" ]; then cat "$comment" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"; fi
  : > "$work/outputs"
  if [ -z "$result" ]; then echo "status=$status" >> "${GITHUB_OUTPUT:-/dev/null}"; fi
  if [ -n "$record$result" ]; then
    docker run "${locked[@]}" --network none -v "$(dirname "${result:-$record}"):/in:ro" "$1" \
      gate-outputs --result /in/gate_result.json 2> /dev/null \
      | grep -xE 'status=[a-z_]+|net_kg_co2e_yr=-?[0-9]+\.[0-9]|net_kg_co2e_yr=|coverage=[0-9]+/[0-9]+|reason=[a-z_]*' \
      | tee -a "${GITHUB_OUTPUT:-/dev/null}" > "$work/outputs"
    cat "$work/outputs"
  fi
  if [ -z "$comment" ]; then  # the run's page says something also when there is no comment
    status="$(sed -n 's/^status=//p' "$work/outputs")"
    reason="$(sed -n 's/^reason=//p' "$work/outputs")"
    echo "EmissionGate: **${status:-$2}**${reason:+ (\`$reason\`)}" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  fi
}

plan_file() {  # $1: name, $2: path. Checked here: inside the container every path looks right.
  local file dir to="/plans/$1.json"
  file="$(realpath -e "$2")" || fail "$1 is missing: did the step that writes it run?"
  if [ -d "$file" ]; then to="/plans/$1"; fi  # one plan for each project
  [[ ( -f "$file" || -d "$file" ) && "$file" != *,* ]] \
    || fail "$1 must be a plain file or a directory, without a comma in its path"
  dir="$file"
  while :; do
    [ ! -e "$dir/.git" ] || fail "$1 must be outside any checkout, for example in \$RUNNER_TEMP"
    [ "$dir" != "$(dirname "$dir")" ] || break
    dir="$(dirname "$dir")"
  done
  plans+=(--mount "type=bind,src=$file,dst=$to,readonly")
  options+=("--$1" "$to")
}

org_config() {  # the organisation's defaults, from the workflow and never from the pull request
  org=()
  [ -n "${ORG_CONFIG:-}" ] || return 0
  local dir
  dir="$(realpath -e "$ORG_CONFIG")" || fail "org-config is missing: did its checkout step run?"
  [ -f "$dir/config.yml" ] || fail "org-config must be a directory with a config.yml"
  [[ "$dir/" != "$1/"* ]] || fail "org-config must be outside \`path\`"
  org=(-v "$dir:/org:ro" -e EG_ORG_CONFIG=/org)
}

checkout() {  # $1: a path that must be the root of a checkout without a token in it. Sets `estate`.
  estate="$(realpath -e "$1")"
  [ -d "$estate/.git" ] || fail "path must be the root of the checkout"
  ! grep -qsiE 'extraheader|://[^/[:space:]]+@' "$estate/.git/config" \
    || fail "the checkout holds a token: set persist-credentials: false on actions/checkout"
}

evaluate() {
  [ -z "${GITHUB_TOKEN:-}${EG_MEMBERS_TOKEN:-}" ] || fail "evaluate plans untrusted code and must not be given a token"
  local base="${BASE_SHA:-}"
  if [ -n "$base" ]; then
    need BASE_SHA '[0-9a-f]{40}' "base-sha must be a full commit SHA"
  else  # not the event's base.sha, which can be behind the branch: an old base hides an increase (ADR-0066)
    need INTO '[^[:space:][:cntrl:]]+' "the target branch is not known: run evaluate on pull_request, or give base-sha"
    base="refs/remotes/origin/$INTO"
    # A checkout of a fork has the fork's own branch of that name.
    local url host="${GITHUB_SERVER_URL:-https://github.com}"
    url="$(git config --file "${TARGET:?}/.git/config" --get-all remote.origin.url)" || url=""
    url="${url%/}" url="${url%.git}"
    case "${url,,}" in
      "${host,,}/${GITHUB_REPOSITORY,,}" | "git@${host#https://}:${GITHUB_REPOSITORY,,}" \
        | "ssh://git@${host#https://}/${GITHUB_REPOSITORY,,}") ;;
      *) fail "path must be a checkout of ${GITHUB_REPOSITORY}, the pull request's target, and not of a fork" ;;
    esac
  fi
  need HEAD_SHA '[0-9a-f]{40}' "head-sha must be a full commit SHA"
  need PR_NUMBER '[1-9][0-9]*' "pr-number is missing: run evaluate on pull_request"
  need EG_DATA_ORIGIN 'synthetic|customer' "data-origin must be synthetic or customer"
  local estate telemetry=() plans=() options=() img code=0
  checkout "${TARGET:?}"
  if [ -n "${TELEMETRY:-}" ]; then
    local data
    data="$(realpath -e "$TELEMETRY")"
    [[ "$data/" != "$estate/"* ]] || fail "telemetry must be outside the pull request's checkout"
    telemetry=(-v "$data:/data:ro" -e EG_DATA_DIR=/data)
  fi
  org_config "$estate"
  if [ -n "${PLAN_JSON:-}" ]; then plan_file plan-json "$PLAN_JSON"; fi
  if [ -n "${BASE_PLAN:-}" ]; then plan_file base-plan "$BASE_PLAN"; fi
  if [ -n "${HEAD_PLAN:-}" ]; then plan_file head-plan "$HEAD_PLAN"; fi
  img="$(image)"
  fresh "$work/out"
  fresh "$evidence"
  said docker run "${locked[@]}" --network none -v "$estate:/estate:ro" -v "$work/out:/work" \
    ${telemetry[@]+"${telemetry[@]}"} ${org[@]+"${org[@]}"} ${plans[@]+"${plans[@]}"} \
    -e EG_DATA_ORIGIN -e EG_COUNTRY_ISO -e EG_LOG -e "EG_IMAGE=$img" "$img" \
    gate --ci --config-from-base --estate-dir /estate --base "$base" --head "$HEAD_SHA" \
    --pr "$PR_NUMBER" --repo "${GITHUB_REPOSITORY:?}" ${options[@]+"${options[@]}"} || code=$?
  report "$img" refused  # the ledger is kept also when the run failed
  return "$code"
}

# --- the sweep (ADR-0070) -----------------------------------------------------------------------------
swept() {  # $1: the exit code, $2: what the drafts are called. Keeps the run and says how many there are.
  "$here/collect.sh" "$work/out/runs" "$evidence"
  local drafts status=done
  drafts="$(find "$evidence" -mindepth 3 -maxdepth 3 -path '*/prs/*.md' ! -name '*.escalated.md' | wc -l)"
  [ "$1" = 0 ] || status=refused
  printf 'status=%s\ndrafts=%d\n' "$status" "$drafts" | tee -a "${GITHUB_OUTPUT:-/dev/null}"
  echo "EmissionGate sweep: **$status**, $drafts $2" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
}

queries() {
  [ -z "${GITHUB_TOKEN:-}${EG_MEMBERS_TOKEN:-}" ] || fail "queries needs no token"
  local plans=() options=() img
  [ -n "${PLAN_JSON:-}" ] || fail "queries needs plan-json"
  [[ "${PROJECT:-}" != -* ]] || fail "project cannot begin with a dash"
  plan_file plan-json "$PLAN_JSON"
  img="$(image)"
  fresh "$work/out"
  fresh "$work/queries"
  said docker run "${locked[@]}" --network none -v "$work/out:/work" "${plans[@]}" "$img" \
    metrics queries "${options[@]}" --project "${PROJECT:-}" --out /work/queries \
    || fail "the queries were not made"
  "$here/collect.sh" "$work/out/queries" "$work/queries"
  mkdir -p "$work/queries/answers"
}

sweep() {
  [ -z "${GITHUB_TOKEN:-}${EG_MEMBERS_TOKEN:-}" ] || fail "sweep plans code and must not be given a token"
  need EG_DATA_ORIGIN 'synthetic|customer' "data-origin must be synthetic or customer"
  [ -n "${PLAN_JSON:-}" ] || fail "sweep needs plan-json, made against real state"
  [[ "/${DIRECTORY:-}/" != */../* && "${DIRECTORY:-}" != /* && "${DIRECTORY:-}" != *:* ]] \
    || fail "directory must be below path"
  local estate plans=() options=() org=() img code=0
  checkout "${TARGET:?}"
  org_config "$estate"
  plan_file plan-json "$PLAN_JSON"
  img="$(image)"
  fresh "$work/out"
  fresh "$evidence"
  mkdir -p "$work/out/data"
  if [ -n "${TELEMETRY:-}" ]; then
    local data
    data="$(realpath -e "$TELEMETRY")"
    [[ "$data/" != "$estate/"* ]] || fail "telemetry must be outside the checkout"
    cp -R --no-preserve=ownership "$data/." "$work/out/data/"
  fi
  if [ -n "${CLOUDWATCH:-}" ]; then
    local answers
    answers="$(realpath -e "$CLOUDWATCH")"
    said docker run "${locked[@]}" --network none -v "$work/out:/work" -v "$answers:/queries:ro" "$img" \
      metrics import --cloudwatch /queries --data-dir /work/data --data-origin "$EG_DATA_ORIGIN" \
      || fail "the answers of CloudWatch cannot be used"
  fi
  said docker run "${locked[@]}" --network none -v "$estate:/estate:ro" -v "$work/out:/work" \
    ${org[@]+"${org[@]}"} "${plans[@]}" -e "EG_ESTATE_DIR=/estate/${DIRECTORY:-}" -e EG_DATA_DIR=/work/data \
    -e EG_DATA_ORIGIN -e EG_COUNTRY_ISO -e EG_LOG -e "EG_IMAGE=$img" -e GITHUB_ACTIONS -e GITHUB_TRIGGERING_ACTOR \
    "$img" run --mode offline "${options[@]}" --approve || code=$?
  swept "$code" "drafts. The artefact has them, with the report"
  return "$code"
}

# --- publish: a network that reaches the GitHub API on port 443 and nothing else ----------------------
# Names of this run only, so two jobs on one host do not touch each other's network or rules.
id="$(od -An -N5 -tx1 /dev/urandom | tr -d ' \n')"
NET="emissiongate-$id"
BRIDGE="eg-$id"  # at most 15 characters
PORT=47811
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
  docker rm --force "$NET-listener" > /dev/null 2>&1 || true
  docker network rm "$NET" > /dev/null 2>&1 || true
}
reaches() { timeout 5 bash -c "exec 3<> /dev/tcp/$1/${2:-443}" 2> /dev/null; }  # address, port
lookup() {  # the API's IPv4 addresses
  # Some GitHub-hosted runs send the API through a proxy on the runner itself (127.0.0.2, seen Dec 2026).
  # A container cannot reach that address, and through a proxy "GitHub's API only" would be the proxy's
  # promise and not ours. So then ask the network's own DNS server for the real address.
  local found
  found="$(getent ahostsv4 "$API_HOST" | awk '{print $1}')" || true
  if grep -q '^127\.' <<< "$found"; then
    found="$(resolvectl query -4 --legend=no "$API_HOST" | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}')" || true
  fi
  grep -v '^127\.' <<< "$found" | sort -u || true
}
api_addresses() {
  # GitHub answers with one of many addresses, and one can be refusing connections. The network below
  # allows only what is found here, so take addresses this runner reaches, and ask again if there is none.
  local ip found
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    found=""
    for ip in $(lookup); do
      [[ "$ip" =~ ^[0-9.]+$ ]] || fail "unexpected address $ip"
      if reaches "$ip"; then found="$found $ip"; fi
    done
    if [ -n "$found" ]; then echo "$found"; return; fi
    sleep 2
  done
  fail "the runner cannot reach $API_HOST:443"
}
restricted_network() {
  local ip
  addresses="$(api_addresses)"
  trap closed EXIT
  docker network create --driver bridge --ipv6=false \
    --opt "com.docker.network.bridge.name=$BRIDGE" "$NET" > /dev/null
  # Inserted at the top, so the last one is matched first: allow the API, refuse the rest.
  rule DOCKER-USER -i "$BRIDGE" -j REJECT
  rule INPUT -i "$BRIDGE" -j REJECT  # the runner's own services
  network=(--network "$NET" --dns 127.0.0.1)  # no resolver: names come from --add-host only
  for ip in $addresses; do
    rule DOCKER-USER -i "$BRIDGE" -d "$ip" -p tcp --dport 443 -j ACCEPT
    network+=(--add-host "$API_HOST:$ip")
  done
}
listener() {  # $1: image. Something on the runner itself that an unrestricted container could reach.
  docker run --detach --name "$NET-listener" "${locked[@]}" --network host --entrypoint python "$1" \
    -I -m http.server "$PORT" --directory /work > /dev/null
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if reaches 127.0.0.1 "$PORT"; then return; fi
    sleep 0.5
  done
  fail "the probe's own listener did not start"
}
refusals() {  # packets our REJECT rule has stopped
  sudo iptables -w -nvxL DOCKER-USER | awk -v b="$BRIDGE" '$3 == "REJECT" && index($0, b) {print $1}'
}
explain() {  # why the probe failed: this run's own addresses and rules, nothing secret
  local ip chain
  [ -n "${addresses:-}" ] && [ "${#network[@]}" -gt 0 ] || return 0
  for ip in $addresses; do
    if reaches "$ip"; then echo "the runner reaches $ip"; else echo "the runner does not reach $ip"; fi
  done
  for chain in DOCKER-USER INPUT; do
    echo "$chain (packets, bytes, rule):"
    sudo iptables -w -nvxL "$chain" | grep "$BRIDGE" || true
  done
}
probe() {  # $1: image. Runs without the token, before anything that has it.
  docker run "${locked[@]}" ${network[@]+"${network[@]}"} -e "PORT=$PORT" -e "API_HOST=$API_HOST" \
    --entrypoint python "$1" -I -c '
import os, socket, sys, time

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

api = os.environ["API_HOST"]
gateway = open("/proc/net/route").read().split("\n")[1].split()[2]
gateway = ".".join(str(b) for b in bytes.fromhex(gateway)[::-1])
wrong = []
# The first connection on a network this new can fail. Only this check is repeated: it asks whether the
# way is open, and the ones below, whether anything else is, get one try each and must all fail.
for attempt in range(1, 11):
    try:
        socket.create_connection((api, 443), timeout=4).close()
        break
    except OSError as exc:
        print(f"attempt {attempt} to reach {api}:443: {exc!r}")
        time.sleep(1)
else:
    wrong.append("GitHub API is not reachable")
for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53), ("169.254.169.254", 80), ("168.63.129.16", 80), (gateway, 22), (gateway, int(os.environ["PORT"]))):
    if opens(host, port):
        wrong.append(f"{host}:{port} is reachable")
if opens(api, 80):
    wrong.append("port 80 is open")
for name in ("example.com", "github.com" if api != "github.com" else "example.org", f"x.{api}"):
    if resolves(name):
        wrong.append(f"{name} resolves")
print("egress:", "; ".join(wrong) or f"only {api}:443")
sys.exit(bool(wrong))
' || { explain; fail "the publish network is not restricted to the GitHub API"; }
}

publish() {
  need HEAD_SHA '[0-9a-f]{40}' "head-sha must be a full commit SHA: run publish on workflow_run"
  need EG_DATA_ORIGIN 'synthetic|customer' "data-origin must be synthetic or customer"
  need RESTRICT_EGRESS 'true|false' "restrict-egress must be true or false"
  need REPORT 'both|comment|check-run' "report must be both, comment or check-run"
  [ -n "${GITHUB_TOKEN:-}" ] || fail "publish needs github-token"
  [ -n "${BASE_BRANCH:-}" ] || fail "base-branch is missing"
  local trusted img code=0 evaluation="$work/evaluation" ca=()
  trusted="$(realpath -e "${TARGET:?}")"
  # Without the organisation's file gate-publish fails the check, and says why.
  if [ -n "${ORG_CONFIG:-}" ] && [ ! -f "$ORG_CONFIG/config.yml" ]; then
    fresh "$work/no-org-config"
    org=(-v "$work/no-org-config:/org:ro" -e EG_ORG_CONFIG=/org)
  else
    org_config "$trusted"
  fi
  if [ -n "${EVALUATION:-}" ]; then
    # A download that failed leaves nothing. Go on without it, so the check says "unusable" and an
    # older result does not stay in place.
    if [ -d "$EVALUATION" ]; then evaluation="$(realpath -e "$EVALUATION")"; else fresh "$evaluation"; fi
  fi
  if [ -n "${CA_BUNDLE:-}" ]; then
    ca=(-v "$(realpath -e "$CA_BUNDLE"):/ca.pem:ro" -e SSL_CERT_FILE=/ca.pem)
  fi
  img="$(image)"
  mkdir -p "$work/evaluation"
  fresh "$work/out"
  fresh "$evidence"
  network=()
  if [ "$RESTRICT_EGRESS" = true ]; then
    restricted_network
    listener "$img"
    probe "$img"
    [ "$(refusals)" -gt 0 ] || fail "the firewall rules did not take effect"
  fi
  said docker run "${locked[@]}" --memory 3g ${network[@]+"${network[@]}"} -v "$trusted:/estate:ro" \
    -v "$evaluation:/evaluation:ro" -v "$work/out:/work" ${ca[@]+"${ca[@]}"} ${org[@]+"${org[@]}"} \
    -e GITHUB_TOKEN -e EG_MEMBERS_TOKEN -e "GITHUB_API_URL=$api_url" -e EG_DATA_ORIGIN -e EG_LOG \
    -e "EG_IMAGE=$img" "$img" \
    gate-publish --evaluation /evaluation --repo "${GITHUB_REPOSITORY:?}" --head-sha "$HEAD_SHA" \
    --base-branch "$BASE_BRANCH" --report "$REPORT" --config-repo /estate || code=$?
  # No result: refused, or (exit 0) the pull request has moved on and nothing was published.
  if [ "$code" = 0 ]; then report "$img" stale; else report "$img" refused; fi
  return "$code"
}

deliver() {
  need EG_DATA_ORIGIN 'synthetic|customer' "data-origin must be synthetic or customer"
  need RESTRICT_EGRESS 'true|false' "restrict-egress must be true or false"
  need ENVIRONMENT '[A-Za-z0-9_][A-Za-z0-9_. -]*' "deliver needs environment, whose reviewers approved this job"
  need GITHUB_RUN_ID '[0-9]+' "deliver runs in GitHub Actions"
  need GITHUB_RUN_ATTEMPT 1 "a run that is started again has its old approval: start a new one"
  [ -n "${GITHUB_TOKEN:-}" ] || fail "deliver needs github-token, best of a GitHub App"
  local estate source runs run img code=0 ca=() org=()
  checkout "${TARGET:?}"
  org_config "$estate"
  source="$(realpath -e "${SWEEP_RUN:?deliver needs sweep-run}")" || fail "sweep-run is missing: was the artefact downloaded?"
  [[ "$source/" != "$(realpath -m "$work")"/* ]] || fail "sweep-run must be outside the Action's own directory"
  runs="$(find "$source" -mindepth 2 -maxdepth 2 -type f -name evidence.json)"
  [ "$(grep -c . <<< "$runs")" = 1 ] || fail "sweep-run must hold one run"
  run="$(basename "$(dirname "$runs")")"
  [[ "$run" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || fail "the run has an unexpected name"
  if [ -n "${CA_BUNDLE:-}" ]; then
    ca=(-v "$(realpath -e "$CA_BUNDLE"):/ca.pem:ro" -e SSL_CERT_FILE=/ca.pem)
  fi
  img="$(image)"
  fresh "$work/out"
  fresh "$evidence"
  network=()
  if [ "$RESTRICT_EGRESS" = true ]; then
    restricted_network
    listener "$img"
    probe "$img"
    [ "$(refusals)" -gt 0 ] || fail "the firewall rules did not take effect"
  fi
  said docker run "${locked[@]}" ${network[@]+"${network[@]}"} -v "$estate:/estate:ro" -v "$source:/in:ro" \
    -v "$work/out:/work" ${ca[@]+"${ca[@]}"} ${org[@]+"${org[@]}"} \
    -e GITHUB_TOKEN -e "GITHUB_API_URL=$api_url" -e GITHUB_ACTIONS=true -e GITHUB_RUN_ID -e GITHUB_RUN_ATTEMPT \
    -e EG_DATA_ORIGIN -e EG_LOG \
    -e "EG_IMAGE=$img" "$img" \
    deliver "/in/$run" --repo "${GITHUB_REPOSITORY:?}" --checkout /estate --environment "$ENVIRONMENT" || code=$?
  "$here/collect.sh" "$work/out/runs" "$evidence"
  [ "$code" != 0 ] || echo "status=done" >> "${GITHUB_OUTPUT:-/dev/null}"
  [ "$code" = 0 ] || echo "status=refused" >> "${GITHUB_OUTPUT:-/dev/null}"
  return "$code"
}

evidence() {  # what publish left is checked, and with a key copied without names, before anyone signs it
  [ -z "${GITHUB_TOKEN:-}${EG_MEMBERS_TOKEN:-}" ] || fail "evidence needs no token"
  local source img run runs
  source="$(realpath -e "${TARGET:?}")" || fail "path is missing: was the artefact of publish downloaded?"
  # Both are emptied below. Paths that exist, so a link cannot hide it.
  [[ "$source/" != "$(realpath -m "$work")"/* ]] || fail "path must be a copy outside the Action's own directory"
  runs="$(find "$source" -mindepth 2 -maxdepth 2 -type f -name evidence.json)"
  [ "$(grep -c . <<< "$runs")" = 1 ] || fail "path must hold the evidence of one run"
  run="$(basename "$(dirname "$runs")")"
  [[ "$run" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || fail "the run has an unexpected name"
  img="$(image)"
  fresh "$work/out"
  fresh "$evidence"
  said docker run "${locked[@]}" --network none -v "$source:/in:ro" "$img" evidence verify "/in/$run" \
    || fail "the evidence is not as it was written"
  if [ -n "${EG_PSEUDONYM_KEY:-}" ]; then
    mkdir -p "$work/out/runs"
    said docker run "${locked[@]}" --network none -v "$source:/in:ro" -v "$work/out:/work" -e EG_PSEUDONYM_KEY \
      "$img" evidence pseudonymise "/in/$run" --out "/work/runs/$run" || fail "the copy without names was not made"
    source="$work/out/runs"
  fi
  [ -f "$source/$run/evidence.json" ] || fail "the copy without names is not there"
  "$here/collect.sh" "$source/$run" "$evidence/$run"  # what was checked, and nothing beside it
}

case "${1:-}" in
  evaluate) evaluate ;;
  publish) publish ;;
  evidence) evidence ;;
  queries) queries ;;
  sweep) sweep ;;
  deliver) deliver ;;
  check-egress)
    img="$(image)"
    restricted_network
    listener "$img"
    probe "$img"
    [ "$(refusals)" -gt 0 ] || fail "the firewall rules did not take effect"
    # The probe must be able to fail: the default network is not restricted.
    network=()
    if (probe "$img") 2> /dev/null; then fail "the egress probe is blind"; fi
    ;;
  *) fail "command must be evaluate, publish, evidence, queries, sweep or deliver" ;;
esac
