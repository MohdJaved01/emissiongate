#!/usr/bin/env bash
# Run a command sandboxed for untrusted configuration (ADR-0025, THREAT_MODEL B3). Linux only.
#
#   scripts/sandbox.sh --read estate --read engine --write "$RUNNER_TEMP/eg-out" -- emissiongate gate ...
#
# The command runs under bubblewrap in new network, mount, PID, IPC and UTS namespaces:
#   - no network: only a loopback interface; no route out and no DNS;
#   - it sees only /usr, /etc and /opt (read-only), the --read trees (read-only) and the --write
#     directories. /tmp, /run and /var/tmp are private and empty, and /home is empty. No socket
#     on the host (docker, dbus, systemd-resolved), no runner file and no runner process is
#     visible to it;
#   - it runs as the dedicated system user emissiongate-sandbox, with group nogroup, no
#     supplementary groups, no capabilities and no_new_privs, so sudo and setuid binaries
#     cannot elevate. bwrap runs unprivileged, as that user;
#   - every --write directory must be new or empty. It is created for, and owned by, the sandbox
#     user;
#   - its environment is an allowlist: PATH, the locale, CI, GITHUB_ACTIONS and the engine's EG_*
#     settings (ENGINE_VARS below, which check_sandbox.py reads too);
#   - it cannot create user namespaces of its own (--disable-userns), so it never holds
#     capabilities, even namespaced ones;
#   - when the command exits, every process left in the sandbox dies with it.
# The script needs passwordless sudo and bubblewrap (`apt-get install bubblewrap` in an earlier
# step, which has network). If either is missing it fails; it never runs the command unsandboxed.
set -euo pipefail

SANDBOX_USER=emissiongate-sandbox
ENGINE_VARS="EG_COUNTRY_ISO EG_DATA_DIR EG_DATA_ORIGIN EG_DEVICE_LIFESPAN_YEARS EG_ESTATE_DIR EG_FACTORS_DIR
EG_GRID_SNAPSHOT_DIR EG_LLM_PROVIDER EG_MODEL_LARGE EG_MODEL_SMALL EG_NUM_CTX EG_OLLAMA_URL
EG_POLICY EG_PREDICTIONS_DIR EG_RUNS_DIR EG_THINK_LARGE EG_THINK_SMALL EG_TOFU_BIN
EG_TOFU_PLUGIN_DIR EG_REQUIRE_TOFU"
usage() { echo "usage: $0 [--read DIR]... [--write DIR]... -- command [args...]" >&2; exit 2; }
die() { echo "sandbox.sh: $*" >&2; exit 2; }

command -v bwrap >/dev/null || die "bubblewrap (bwrap) is not installed"
command -v setfacl >/dev/null || die "setfacl (package acl) is not installed"
if ! id "$SANDBOX_USER" >/dev/null 2>&1; then
  sudo useradd --system --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin "$SANDBOX_USER"
fi
uid="$(id -u "$SANDBOX_USER")"
gid="$(getent group nogroup | cut -d: -f3)"

mounts=(
  --ro-bind /usr /usr --ro-bind /etc /etc
  --proc /proc --dev /dev
  --perms 01777 --tmpfs /tmp --perms 01777 --tmpfs /var/tmp
  --tmpfs /run --tmpfs /home --tmpfs /root
)
# Interpreters from actions/setup-python live in the tool cache; nothing else under /opt is needed.
if [ -d /opt/hostedtoolcache ]; then
  mounts+=(--ro-bind /opt/hostedtoolcache /opt/hostedtoolcache)
fi
for link in bin sbin lib lib64 lib32; do  # merged-/usr systems: /bin -> usr/bin and so on
  if [ -L "/$link" ]; then mounts+=(--symlink "$(readlink "/$link")" "/$link"); fi
done
git_safe=()
writes=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --read)
      [ "$#" -ge 2 ] || usage
      dir="$(realpath -e "$2")"
      mounts+=(--ro-bind "$dir" "$dir")
      git_safe+=("$dir")
      shift 2
      ;;
    --write)
      [ "$#" -ge 2 ] || usage
      mkdir -p "$2"
      dir="$(realpath -e "$2")"
      [ -z "$(ls -A "$dir")" ] || die "--write $2 must be a new or empty directory"
      sudo chown "$uid:$gid" "$dir"
      sudo chmod 0755 "$dir"
      writes+=("$dir")
      shift 2
      ;;
    --) shift; break ;;
    *) usage ;;
  esac
done
[ "$#" -gt 0 ] || usage
for dir in ${writes[@]+"${writes[@]}"}; do mounts+=(--bind "$dir" "$dir"); done
# The private /home holds only the parents bwrap made for those binds; nothing may be written there.
mounts+=(--remount-ro /home --remount-ro /root)

# bwrap opens the sources as the sandbox user, before it enters the namespaces, so each source's
# parents need traversal (x only) for that moment. Inside, /home is an empty tmpfs and the host
# filesystem is gone, so this exposes nothing to the command. The grants are removed afterwards.
parents=()
for dir in ${git_safe[@]+"${git_safe[@]}"} ${writes[@]+"${writes[@]}"}; do
  parent="$(dirname "$dir")"
  while [ "$parent" != / ]; do
    parents+=("$parent")
    parent="$(dirname "$parent")"
  done
done
# Only where it cannot traverse already: a named-user ACL entry overrides the "other"
# permissions, so granting x where it has r-x would take reading away.
granted=()
ungrant() {
  for dir in ${granted[@]+"${granted[@]}"}; do
    sudo setfacl -x "u:$SANDBOX_USER" "$dir" 2>/dev/null || true
  done
}
trap ungrant EXIT
for dir in ${parents[@]+"${parents[@]}"}; do
  if ! sudo -u "$SANDBOX_USER" test -x "$dir"; then
    sudo setfacl -m "u:$SANDBOX_USER:x" "$dir"
    granted+=("$dir")
  fi
done

envs=("PATH=$PATH" "HOME=/tmp" "TMPDIR=/tmp" "LANG=${LANG:-C.UTF-8}" "PYTHONDONTWRITEBYTECODE=1")
# git refuses a repository owned by another user; name exactly the read-only trees as safe.
envs+=("GIT_CONFIG_COUNT=${#git_safe[@]}")
i=0
for dir in ${git_safe[@]+"${git_safe[@]}"}; do
  envs+=("GIT_CONFIG_KEY_$i=safe.directory" "GIT_CONFIG_VALUE_$i=$dir")
  i=$((i + 1))
done
for name in CI GITHUB_ACTIONS LC_ALL TZ $ENGINE_VARS; do
  if [ -n "${!name+set}" ]; then envs+=("$name=${!name}"); fi
done

cwd="$(pwd)"
set +e
# Drop to the sandbox user first (no groups, no_new_privs), then let bwrap build the namespaces
# unprivileged, through a user namespace. Ubuntu's AppArmor profile for bwrap allows that, and it
# confines bwrap's child so that it holds no capabilities. bwrap itself drops them all, too.
sudo setpriv --reuid="$uid" --regid="$gid" --clear-groups --no-new-privs -- \
  bwrap --die-with-parent --new-session --disable-userns \
  --unshare-user --unshare-net --unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup-try \
  "${mounts[@]}" --chdir "$cwd" -- \
  env -i "${envs[@]}" "$@"
status=$?
set -e
sudo pkill -KILL -u "$SANDBOX_USER" 2>/dev/null || true  # belt and braces: the PID namespace is gone
exit "$status"
