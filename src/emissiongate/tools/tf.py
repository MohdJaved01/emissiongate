"""OpenTofu, plan-only (AGENTS.md invariants 3, 7, 10).

Only `init`, `fmt`, `validate`, `plan`, `show` and `version` can run. `init` always uses
`-plugin-dir` (the local provider mirror, ADR-0014), so nothing downloads anything. A workspace
is a temporary copy of the estate, initialised once and reused for every candidate.
"""

from __future__ import annotations

import json
import os
import posixpath
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from emissiongate.contracts import PlanResult

ALLOWED_SUBCOMMANDS = frozenset({"init", "fmt", "validate", "plan", "show", "version"})
# The only variables tofu inherits (ADR-0024). Everything else is dropped: credentials, tokens,
# proxies, TF_CLI_ARGS*, TF_VAR_*, TF_PLUGIN_CACHE_DIR, TF_LOG and anything a runner adds later.
# The rest are what a process needs to start on Linux, macOS and Windows.
PASS_THROUGH = frozenset(
    {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"}
)
DUMMY_AWS_KEY = "emissiongate-offline"
# Pointed at an empty per-workspace directory, so neither tofu nor the AWS provider finds
# ~/.terraformrc (credentials, provider installation), ~/.aws or a plugin cache.
HOME_VARS = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "TMPDIR",
    "TMP",
    "TEMP",
)
STDERR_TAIL_BYTES = 4096
SKIP_NAMES = {".terraform", ".terraform.lock.hcl", "terraform.tfstate", "plan.bin", ".git"}


class TofuError(RuntimeError):
    pass


class TofuNotFound(TofuError):
    pass


class ProviderMirrorMissing(TofuError):
    pass


FMT_WOULD_CHANGE = 3  # exit code of `tofu fmt -check` when a file is not formatted


@dataclass(frozen=True)
class TofuConfig:
    bin: str
    plugin_dir: Path
    timeout_s: int = 300
    # Shared TF_DATA_DIR: providers are installed from the mirror once per machine, not once per
    # workspace (each fresh copy of the 800 MB provider binary costs a cold start and a rescan).
    data_dir: Path | None = None
    # Sandbox mode, for untrusted configuration (the gate): the copied inputs are read-only.
    sandbox: bool = False


def resolve_bin(name: str) -> str | None:
    if Path(name).is_file():
        return str(Path(name))
    return shutil.which(name)


def check_ready(cfg: TofuConfig) -> str:
    """Return the tofu path, or raise a clear error that tells the human what to run."""
    path = resolve_bin(cfg.bin)
    if not path:
        raise TofuNotFound(f"OpenTofu binary {cfg.bin!r} not found. Install OpenTofu >= 1.8.")
    mirror = cfg.plugin_dir / "registry.opentofu.org" / "hashicorp" / "aws"
    if not mirror.is_dir():
        raise ProviderMirrorMissing(
            f"provider mirror missing at {cfg.plugin_dir}. A human runs `make providers` once "
            "in a checkout, or saves `emissiongate versions-tf` as versions.tf and runs "
            "`tofu providers mirror` there (the only networked step, ADR-0014)."
        )
    return path


def tail(text: str, limit: int = STDERR_TAIL_BYTES) -> str:
    data = text.encode("utf-8", errors="replace")
    return data[-limit:].decode("utf-8", errors="replace")


def _env(home: Path, data_dir: Path | None = None) -> dict[str, str]:
    """tofu's whole environment: an allowlist, never the parent's (GATE §6, ADR-0024).

    Untrusted configuration must not be able to read a token, and the runner must not be able to
    change what tofu does (`TF_CLI_ARGS`, `TF_VAR_*`, a CLI config with a network mirror)."""
    home.mkdir(parents=True, exist_ok=True)
    cli_config = home / "tofu.rc"
    cli_config.write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k.upper() in PASS_THROUGH}
    env.update({var: str(home) for var in HOME_VARS})
    env.update(
        {
            "TF_IN_AUTOMATION": "1",
            "CHECKPOINT_DISABLE": "1",
            "TF_INPUT": "0",
            "TF_CLI_CONFIG_FILE": str(cli_config),
            # Defence in depth for any provider configuration the generated override does not
            # reach: the credential chain stops at these dummy keys and never asks the instance
            # metadata service. They are not credentials.
            "AWS_ACCESS_KEY_ID": DUMMY_AWS_KEY,
            "AWS_SECRET_ACCESS_KEY": DUMMY_AWS_KEY,
            "AWS_EC2_METADATA_DISABLED": "true",
        }
    )
    if data_dir is not None:
        data_dir.mkdir(parents=True, exist_ok=True)
        env["TF_DATA_DIR"] = str(data_dir)
    return env


def read_only(root: Path) -> None:
    """Make every file under `root` read-only; directories stay writable for tofu's own output
    (the lock file and `plan.bin`)."""
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            path.chmod(0o444)


def _writable(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            path.chmod(0o644)


def copy_estate(src: Path, dest: Path) -> None:
    for item in src.iterdir():
        if item.name in SKIP_NAMES or item.name.endswith(".tfstate"):
            continue
        if item.is_dir():
            shutil.copytree(item, dest / item.name, ignore=shutil.ignore_patterns(*SKIP_NAMES))
        else:
            shutil.copy2(item, dest / item.name)


@dataclass
class CommandResult:
    args: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int

    @property
    def command(self) -> str:
        return "tofu " + " ".join(self.args)


class Workspace:
    """A temporary copy of an estate directory with providers initialised from the mirror."""

    def __init__(
        self,
        cfg: TofuConfig,
        estate_dir: Path,
        folder: str = "",
        select: str | None = None,
        var_files: Iterable[str] = (),
    ) -> None:
        """`folder` is the directory to plan, below `estate_dir`; `select` is the OpenTofu
        workspace; `var_files` are paths from `estate_dir`."""
        self.cfg = cfg
        self.select = select
        self.var_args = tuple(
            f"-var-file={posixpath.relpath(name, folder or '.')}" for name in var_files
        )
        self.estate_dir = estate_dir
        self.bin = check_ready(cfg)
        self._tmp = tempfile.TemporaryDirectory(prefix="eg-tofu-")
        self.top = Path(self._tmp.name)
        self.dir = self.top / folder
        # tofu's home is outside the configuration it plans, so nothing in it can be read as input
        self._home = tempfile.TemporaryDirectory(prefix="eg-tofu-home-")
        self.home = Path(self._home.name)
        copy_estate(estate_dir, self.top)
        if cfg.sandbox:
            read_only(self.top)
        self.history: list[CommandResult] = []
        self._initialised = False
        self._before: set[str] | None = None
        self._baseline: tuple[PlanResult, dict | None] | None = None

    def __enter__(self) -> Workspace:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self.cfg.sandbox:
            _writable(self.top)  # Windows cannot delete read-only files
        self._tmp.cleanup()
        self._home.cleanup()

    def run(self, *args: str) -> CommandResult:
        if not args or args[0] not in ALLOWED_SUBCOMMANDS:
            raise TofuError(f"subcommand {args[:1]} is not allowed (plan-only module)")
        start = time.monotonic()
        try:
            proc = subprocess.run(  # noqa: S603 no shell; the subcommand is checked above
                [self.bin, *args],
                cwd=self.dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.cfg.timeout_s,
                env=_env(self.home, self.cfg.data_dir)
                | ({"TF_WORKSPACE": self.select} if self.select else {}),
                check=False,
            )
            code, out, err = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            code, out, err = 124, "", f"timeout after {exc.timeout}s"
        result = CommandResult(list(args), code, out, err, int((time.monotonic() - start) * 1000))
        self.history.append(result)
        return result

    def add_file(self, name: str, text: str) -> None:
        """Add a file the engine generates (never PR content) to the configuration root."""
        path = self.dir / name
        if path.exists() or "/" in name or "\\" in name:
            raise TofuError(f"refusing to add {name!r}: it exists or is not a root file name")
        path.write_text(text, encoding="utf-8", newline="\n")
        if self.cfg.sandbox:
            path.chmod(0o444)

    def init(self) -> CommandResult:
        result = self.run(
            "init",
            "-input=false",
            "-no-color",
            "-backend=false",
            f"-plugin-dir={self.cfg.plugin_dir}",
        )
        if result.exit_code != 0:
            raise TofuError(f"tofu init failed: {tail(result.stderr or result.stdout, 800)}")
        self._initialised = True
        return result

    def _ensure_init(self) -> None:
        if not self._initialised:
            self.init()

    def _unformatted(self) -> set[str]:
        """Files of the directory that `tofu fmt` would change."""
        result = self.run("fmt", "-check", "-no-color")
        return {line.strip() for line in result.stdout.splitlines() if line.strip()}

    def check(self, files: dict[str, str] | None = None, attempt: int = 1) -> PlanResult:
        """Write `files`, then fmt -check, validate, plan; restore the originals afterwards."""
        return self._check(files, attempt, show=False)[0]

    def check_json(self, files: dict[str, str], attempt: int = 1) -> tuple[PlanResult, dict | None]:
        """`check`, and `tofu show -json` of the plan if everything passed."""
        return self._check(files, attempt, show=True)

    def _check(
        self, files: dict[str, str] | None, attempt: int, show: bool
    ) -> tuple[PlanResult, dict | None]:
        self._ensure_init()
        if self._before is None:  # code that was not formatted need not be so afterwards
            self._before = self._unformatted()
        originals: dict[Path, bytes | None] = {}
        # `files` come from the engine's renderers (core/patches), never from the PR. In sandbox
        # mode only the files being patched become writable, and only for this check.
        try:
            for rel, text in (files or {}).items():
                path = self.dir / rel
                originals[path] = path.read_bytes() if path.exists() else None
                if path.exists():
                    path.chmod(0o644)
                path.write_text(text, encoding="utf-8", newline="\n")
            steps = [
                ("fmt", "-check", "-no-color"),
                ("validate", "-no-color"),
                (
                    "plan",
                    "-refresh=false",
                    "-input=false",
                    "-no-color",
                    "-lock=false",
                    *(["-out=plan.bin"] if show else []),
                    *self.var_args,
                ),
                *([("show", "-json", "plan.bin")] if show else []),
            ]
            for step in steps:
                result = self.run(*step)
                if step[0] == "fmt" and result.exit_code == FMT_WOULD_CHANGE:
                    named = {line.strip() for line in result.stdout.splitlines()}
                    if named <= self._before | {""}:
                        continue
                if result.exit_code != 0:
                    detail = result.stderr or result.stdout
                    if step[0] == "fmt":
                        detail = "fmt -check failed for: " + (result.stdout.strip() or detail)
                    failed = PlanResult(
                        ok=False,
                        command=result.command,
                        exit_code=result.exit_code,
                        stderr_tail=tail(detail),
                        attempt=attempt,
                    )
                    return failed, None
            passed = PlanResult(
                ok=True, command=result.command, exit_code=0, stderr_tail="", attempt=attempt
            )
            return passed, json.loads(result.stdout) if show else None
        finally:
            for path, data in originals.items():
                if data is None:
                    path.unlink(missing_ok=True)
                    continue
                path.chmod(0o644)
                path.write_bytes(data)
                if self.cfg.sandbox:
                    path.chmod(0o444)

    def baseline(self) -> tuple[PlanResult, dict | None]:
        """`plan_json` of the code as it was copied; it plans once."""
        if self._baseline is None:
            self._baseline = self.plan_json()
        return self._baseline

    def plan_json(self) -> tuple[PlanResult, dict | None]:
        """Plan to a file and return `tofu show -json` of it (PR gate, M6.5)."""
        self._ensure_init()
        plan = self.run(
            "plan",
            "-refresh=false",
            "-input=false",
            "-no-color",
            "-lock=false",
            "-out=plan.bin",
            *self.var_args,
        )
        if plan.exit_code != 0:
            return (
                PlanResult(
                    ok=False,
                    command=plan.command,
                    exit_code=plan.exit_code,
                    stderr_tail=tail(plan.stderr or plan.stdout),
                    attempt=1,
                ),
                None,
            )
        show = self.run("show", "-json", "plan.bin")
        ok = show.exit_code == 0
        return (
            PlanResult(
                ok=ok,
                command=show.command,
                exit_code=show.exit_code,
                stderr_tail="" if ok else tail(show.stderr),
                attempt=1,
            ),
            json.loads(show.stdout) if ok else None,
        )


def identity(cfg: TofuConfig) -> str:
    """What plans here: OpenTofu's version, and the providers in the mirror by name and version."""
    mirror = cfg.plugin_dir
    names = [p.relative_to(mirror).as_posix() for p in mirror.glob("*/*/*/*")]
    return "\n".join([version(cfg) or "", *sorted(names)])


def version(cfg: TofuConfig) -> str | None:
    path = resolve_bin(cfg.bin)
    if not path:
        return None
    with tempfile.TemporaryDirectory(prefix="eg-tofu-home-") as home:
        proc = subprocess.run(  # noqa: S603 no shell, fixed arguments
            [path, "version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=_env(Path(home)),
        )
    first = proc.stdout.strip().splitlines()
    return first[0] if first else None
