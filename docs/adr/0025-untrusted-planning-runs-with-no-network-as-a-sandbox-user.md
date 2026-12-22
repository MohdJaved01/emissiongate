# ADR-0025: Untrusted planning runs with no network, as a dedicated user with no privileges

- Status: accepted (2026-12-22, by the maintainer)
- Date: 2026-12-22
- Completes: E1 sandboxed planning (with ADR-0024); part of the E1 reference workflow (egress)
- Changes no invariant. It is how the evaluate job meets invariant 10 ("the gate runs with network
  egress blocked except to the declared SCM API").

## Context

The evaluate job plans the pull request's configuration. The screen (ADR-0023) and the generated
offline provider (ADR-0024) stop every known way that configuration reaches a network or reads
secrets. But a bug in tofu or the provider could still give the PR code execution. Until now that
code would run as the runner user. That user has:

- full network access;
- passwordless `sudo`;
- membership of the `docker` group, and the docker socket is root-equivalent;
- the ability to read other processes it owns through `/proc`, including the runner's worker.

E1 asks for planning "with no network, as an unprivileged user", and for runner egress to be
restricted.

Options:

1. **An egress-filtering action** (such as harden-runner) with an allowlist. It is a third-party action
   that runs with root in the job. It filters by DNS name and IP rather than removing the network.
   And it does nothing about the docker socket, `sudo` or `/proc`.
2. **Run tofu in a container** with `--network none` as a non-root user. That is the E2 image's
   job. It needs the image, which does not exist yet.
3. **A namespace and user sandbox, using bubblewrap.** bubblewrap (`bwrap`, LGPL-2.0-or-later) is
   the Flatpak sandbox. It is packaged by Ubuntu and called as a binary, not linked. Evaluate needs no
   network at all once its inputs are in place (checkouts, the provider mirror, telemetry and the
   installed engine), so the network can be removed, not filtered.

## Decision

Option 3, as `scripts/sandbox.sh`. The evaluate step of the reference workflow uses it, and so does
this repository's CI, to run the whole test suite and the offline demo.

The first draft used only a network namespace with `setpriv` and ACLs. The invariant review showed
that was not enough, because the filesystem, processes and sockets were still shared:

- systemd-resolved, reached over dbus, still resolved names;
- parent-directory ACLs opened the runner's home;
- processes could outlive the step;
- the upload step would follow symlinks the sandbox planted.

The design is therefore:

- **Namespaces.** It runs under `bwrap` in new network, mount, PID, IPC and UTS namespaces.
- **Network.** Only loopback. There is no route out and no DNS.
- **Filesystem.** It sees only `/usr`, `/etc` and `/opt` (read-only, for the interpreter, tofu
  and the engine), the `--read` trees (read-only) and the `--write` directories.
  - `/tmp`, `/run` and `/var/tmp` are private and empty, and so are `/home` and `/root`.
  - No host socket (docker, dbus, systemd-resolved), runner file or runner process is visible.
- **User.** It runs as the dedicated system user `emissiongate-sandbox`, with group `nogroup`, no
  supplementary groups and an empty capability bounding set.
- **Privileges.** `no_new_privs` is set, so `sudo` and setuid binaries cannot elevate. Root is used
  only by `bwrap` to build the namespaces, before `setpriv` switches user.
- **Writes.** It writes only to `--write` directories. Each must be new or empty, and is owned by
  the sandbox user.
- **Lifetime.** When the command exits, the PID namespace ends and every process left in it dies.
- **Environment.** It gets `env -i` with an allowlist: `PATH`, locale, `CI`, `GITHUB_ACTIONS` and
  the engine's named `EG_*` settings. git is told that exactly the read-only trees are safe.
- **Outputs.** `scripts/collect.sh` copies what the sandbox wrote into a fresh directory for
  upload. It refuses symlinks, hard links and anything but plain files and directories. Upload
  steps run as the runner user and would follow links.
- **Evidence.** `scripts/check_sandbox.py` runs inside the sandbox in CI and in the reference
  workflow. It fails if the process:
  - has any interface but loopback, a route to public, metadata or IPv6 addresses, or DNS;
  - can connect to any socket it can see;
  - has capabilities, saved ids or groups beyond its own, or can `sudo`;
  - can see another user's process;
  - can read or write the given runner paths;
  - has an environment outside the allowlist.

  After that check, `make test` and `make demo-offline` run inside the sandbox.

## Consequences

- **Evaluate.** Its egress is removed, not just restricted, and planning runs unprivileged and
  isolated. E1's sandboxed planning is complete when CI passes.
- **Requirements.** The script needs Linux, passwordless `sudo` (GitHub-hosted runners have it) and
  `bubblewrap`, installed in an earlier step that has network. If either is missing it fails; it
  never runs the command unsandboxed. Self-hosted runners without `sudo` need the E2 container.
- **Persistent runners.** The script is meant for ephemeral runners. It kills leftover sandbox
  processes, but the user and ownership changes persist on a reused machine.
- **Publish is still open.** The publish job (`workflow_run`) runs no PR code but holds the token.
  Restricting its egress to the SCM API needs an allowlist, so it is left for a separate decision:
  an egress-filtering action, or the E2 action running in a container on a restricted network.
- **Tests offline.** The test suite now proves it never needs the network, because CI runs it with
  none.
