#!/usr/bin/env bash
# What vars/emissiongate.groovy runs on the agent. Everything comes from the environment.
# shellcheck disable=SC2153 # so these names are not assigned here, and are no typing errors
set -euo pipefail
rm -rf -- "${EG_KEEP:?}" # one of an earlier build, or that the pull request brought: it would be archived as ours
mkdir -- "$EG_KEEP"
fail() { echo "EmissionGate: $*" >&2; exit 2; }
[[ "$EG_IMAGE" =~ ^[A-Za-z0-9][A-Za-z0-9.:/_-]*@sha256:[0-9a-f]{64}$ ]] || fail "give the image by its digest"
[[ "$EG_PR" =~ ^[0-9]+$ ]] || fail "CHANGE_ID is not a number"
[[ "$WORKSPACE$EG_PLAN" != *[:,]* ]] || fail "a path has a colon or a comma"
[[ -e "$EG_PLAN" && ! -L "$EG_PLAN" ]] || fail "there is no plan at $EG_PLAN, or it is a symbolic link"

workspace="$(realpath "$WORKSPACE")"
plan="$(realpath "$EG_PLAN")"

mounts=(-v "$workspace:/estate:ro" -v "$EG_KEEP:/keep")
case "$plan" in
  "$workspace"/*) inside="/estate/${plan#"$workspace"/}" ;; # so that a committed one is noticed
  *) inside=/plan; mounts+=(-v "$plan:/plan:ro") ;;
esac

if [[ -n "$EG_GITLAB" ]]; then
  export GITLAB_TOKEN="$EG_TOKEN"
  where=(-e GITLAB_TOKEN)
  platform=(--gitlab "$EG_GITLAB")
else
  export GITHUB_TOKEN="$EG_TOKEN" EG_MEMBERS_TOKEN="$EG_TOKEN" GITHUB_API_URL="$EG_GITHUB"
  where=(-e GITHUB_TOKEN -e EG_MEMBERS_TOKEN -e GITHUB_API_URL)
  # An App is told its own comments by its ID.
  if [[ "$EG_USER" =~ ^[0-9]+$ ]]; then where+=(-e "EG_GITHUB_APP_ID=$EG_USER"); fi
  platform=()
fi
exec docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 512 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777 --user "$(id -u):$(id -g)" --workdir /tmp \
  -e EG_DATA_ORIGIN=customer "${where[@]}" "${mounts[@]}" "$EG_IMAGE" \
  gate-job --checkout /estate --plan "$inside" --keep /keep/run --repo "$EG_REPO" --pr "$EG_PR" --target "$EG_TARGET" \
  "${platform[@]}"
