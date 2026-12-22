"""Run inside scripts/sandbox.sh: proves the isolation it promises (ADR-0025).

    scripts/sandbox.sh --read . --write "$RUNNER_TEMP/eg-check" -- \
        python3 scripts/check_sandbox.py --not-readable "$HOME/.profile" --not-writable .

Exits non-zero, listing what failed, if the process has any network interface but loopback, can
reach an address or resolve a name, can connect to any socket it can see, has capabilities or
can gain privileges, can see processes or users outside its sandbox, can read or write the given
runner paths, or has anything but the allowlisted environment. Outbound attempts are made on
purpose and must fail. CI and the reference workflow run it; `make test` does not.

With `--negative-control` it runs outside the sandbox and exits zero only if the probes there do
report failures. CI runs that too, so a probe that can never fail is noticed.
"""

from __future__ import annotations

import argparse
import contextlib
import grp
import os
import pwd
import re
import socket
import stat
import subprocess
import sys
from pathlib import Path

USER = "emissiongate-sandbox"
BASE_ENV = re.compile(
    r"PATH|HOME|TMPDIR|LANG|LC_ALL|TZ|CI|GITHUB_ACTIONS|PYTHONDONTWRITEBYTECODE|"
    r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)"
)


def _engine_vars() -> set[str]:
    """The EG_* names sandbox.sh passes in, read from the script itself (one list, not two)."""
    text = Path(__file__).with_name("sandbox.sh").read_text(encoding="utf-8")
    m = re.search(r'^ENGINE_VARS="([^"]*)"', text, re.M)
    if m is None:
        raise SystemExit("check_sandbox.py: ENGINE_VARS not found in sandbox.sh")
    return set(m.group(1).split())


TARGETS = [  # public, metadata services (AWS, Azure), and IPv6
    ("1.1.1.1", 443),
    ("8.8.8.8", 53),
    ("140.82.112.3", 443),
    ("169.254.169.254", 80),
    ("168.63.129.16", 80),
    ("2606:4700:4700::1111", 443),
]
# What a bare runner must fail: the runner user has network, sudo, services and other processes.
# Left out are the probes whose result outside the sandbox depends on the runner image.
NEGATIVE_CONTROL = (
    f"runs as {USER} (real, effective and saved)",
    "group is nogroup",
    "no supplementary groups",
    "no capabilities",
    "no_new_privs is set",
    "sudo is refused",
    "only the loopback interface",
    "no DNS for github.com",
    "no other user's process is visible",
    "a PID namespace of its own",
    "no socket on the host accepts a connection",
    "environment is the allowlist",
)
SOCKET_ROOTS = ["/run", "/var", "/tmp", "/home", "/dev", "/etc", "/root"]


def _connects(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(3)
            s.connect((host, port))
            return True
    except OSError:
        return False


def _can_make_user_namespace() -> bool:
    pid = os.fork()
    if pid == 0:  # in a child, so a success cannot change this process
        try:
            os.unshare(os.CLONE_NEWUSER)
        except OSError:
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status) == 0


def _resolves(name: str) -> bool:
    try:
        socket.getaddrinfo(name, 443)
        return True
    except OSError:
        return False


def _sockets() -> list[str]:
    """Every socket file it can see that accepts a connection."""
    found = []
    for root in SOCKET_ROOTS:
        for dirpath, _dirs, files in os.walk(root, onerror=lambda _e: None):
            for name in files:
                path = os.path.join(dirpath, name)
                with contextlib.suppress(OSError):
                    if not stat.S_ISSOCK(os.lstat(path).st_mode):
                        continue
                    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM, socket.SOCK_SEQPACKET):
                        with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, kind) as s:
                            s.settimeout(2)
                            s.connect(path)
                            found.append(path)
                            break
    return found


def _status() -> dict[str, str]:
    text = Path("/proc/self/status").read_text(encoding="utf-8")
    return dict(line.split(":\t", 1) for line in text.splitlines() if ":\t" in line)


def _other_processes() -> list[str]:
    """Processes of another user; PID 1 is bubblewrap's own init in the new PID namespace."""
    me = os.getuid()
    out = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and entry.name != "1":
            with contextlib.suppress(OSError):
                if entry.stat().st_uid != me:
                    out.append(entry.name)
    return out


def _can_sudo() -> bool:
    try:
        proc = subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False)
    except OSError:
        return False
    return proc.returncode == 0


def _reads(path: Path) -> bool:
    try:
        if path.is_dir():
            os.listdir(path)
        else:
            path.read_bytes()
    except OSError:
        return False
    return True


def _writes(directory: Path) -> bool:
    probe = directory / ".eg-sandbox-probe"
    try:
        probe.write_text("x", encoding="utf-8")
    except OSError:
        return False
    probe.unlink()
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    # Pass a canary the step wrote just before (`echo x > "$RUNNER_TEMP/canary"`), so a path that
    # is unreadable only because it does not exist cannot make this pass.
    ap.add_argument("--not-readable", type=Path, action="append", default=[])
    ap.add_argument("--not-writable", type=Path, action="append", default=[])
    ap.add_argument("--negative-control", action="store_true")
    args = ap.parse_args()

    st = _status()
    sockets = _sockets()
    me = pwd.getpwnam(USER)
    checks = {
        f"runs as {USER} (real, effective and saved)": set(os.getresuid()) == {me.pw_uid},
        "group is nogroup": set(os.getresgid()) == {grp.getgrnam("nogroup").gr_gid},
        "no supplementary groups": not set(os.getgroups()) - {os.getgid()},
        "cannot create a user namespace": not _can_make_user_namespace(),
        "/tmp and HOME are writable": _writes(Path("/tmp")) and _writes(Path(os.environ["HOME"])),
        "no capabilities": all(
            int(st.get(k, "0"), 16) == 0 for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")
        ),
        "no_new_privs is set": st.get("NoNewPrivs", "").strip() == "1",
        "sudo is refused": not _can_sudo(),
        "only the loopback interface": [n for _, n in socket.if_nameindex()] == ["lo"],
        "no DNS for github.com": not _resolves("github.com"),
        "no other user's process is visible": not _other_processes(),
        "a PID namespace of its own": not Path("/proc/2/cmdline").exists()
        or Path("/proc/1/cmdline").read_bytes().startswith(b"bwrap"),
        "no socket on the host accepts a connection": not sockets,
        "environment is the allowlist": all(
            BASE_ENV.fullmatch(k) or k in _engine_vars() for k in os.environ
        ),
    }
    for host, port in TARGETS:
        checks[f"no route to {host}:{port}"] = not _connects(host, port)
    for path in args.not_readable:
        checks[f"cannot read {path}"] = not _reads(path)
    for path in args.not_writable:
        checks[f"cannot write {path}"] = not _writes(path)
    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if sockets:
        print("     reachable:", ", ".join(sockets))
    if args.negative_control:
        paths = [f"cannot read {p}" for p in args.not_readable]
        paths += [f"cannot write {p}" for p in args.not_writable]
        blind = [name for name in (*NEGATIVE_CONTROL, *paths) if checks[name]]
        if all(checks[f"no route to {host}:{port}"] for host, port in TARGETS):
            blind.append("no route (is the runner itself offline?)")
        for name in blind:
            print(f"BLIND {name}: passes outside the sandbox, so it proves nothing inside")
        return 1 if blind else 0
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
