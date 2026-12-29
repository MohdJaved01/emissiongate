"""Every install takes exact, hash-checked versions from requirements/ (THREAT_MODEL B2.5)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
LOCKS = ("runtime", "dev", "build")
# Everything that installs Python packages somewhere code then runs.
INSTALLERS = [
    ROOT / "Makefile",
    ROOT / "README.md",
    ROOT / "docs" / "SWEEP.md",
    ROOT / "Dockerfile",
    *sorted((ROOT / "scripts").glob("*.sh")),
    *sorted((ROOT / ".github" / "workflows").glob("*.y*ml")),
    *sorted((ROOT / "estate-repo" / ".github" / "workflows").glob("*.y*ml")),
]
# The only shapes a pip or uv command may take, after the program name. Anything else fails.
VENV = r"(--python \S+ )?"
ALLOWED = {
    "from the lock": VENV + r"--require-hashes --only-binary :all:"
    r"( -r (engine/)?requirements/(runtime|dev|build)\.txt)+",
    "our own code": VENV + r"--no-deps --no-build-isolation -e (\.|engine)",
    "our own wheel": r'--no-deps ("\$RUNNER_TEMP"|)/dist/\*\.whl',
    "zizmor, from its own lock": r"--require-hashes --only-binary :all: --no-deps "
    r"-r \.github/workflow-lint-requirements\.txt",
    "the documentation site, from its own lock": r"--require-hashes --only-binary :all: "
    r"-r \.github/docs-requirements\.txt",
}
ALLOWED_COMMANDS = re.compile(
    "|".join(f"install {shape}" for shape in ALLOWED.values())
    + r'|wheel --no-deps --no-build-isolation -w ("\$RUNNER_TEMP/dist"|/dist) \.'
    + r"|check|uninstall -y -q pip|venv --python [\d.]+ \.venv"
)
TOOL = re.compile(r"""(?:^|[\s/"'$(])(?:pip3?|pipx|uvx?)["']?\s+(\S.*)$""")


def _commands(text: str) -> list[str]:
    """Arguments of every pip, pipx, uv or uvx command, one per shell command."""
    text = re.sub(r"\\\n\s*", " ", text)
    out = []
    for line in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line).replace("\\", "/")
        for part in re.split(r"&&|\|\||[;|]", line):
            found = TOOL.search(" ".join(part.split()))
            if found:
                out.append(re.sub(r"^pip ", "", found.group(1)))
    return out


def _unlocked(text: str) -> list[str]:
    return [c for c in _commands(text) if not ALLOWED_COMMANDS.fullmatch(c)]


def _entries(name: str) -> list[tuple[Requirement, list[str]]]:
    """(requirement, hashes) for each entry; any line that is neither fails."""
    text = (ROOT / "requirements" / f"{name}.txt").read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    logical = "\n".join(lines).replace("\\\n", " ").splitlines()
    out = []
    for line in logical:
        spec, *hashes = line.split(" --hash=")
        out.append((Requirement(spec.strip()), [h.strip() for h in hashes]))
    return out


def _locked(name: str) -> dict[str, Version]:
    out: dict[str, Version] = {}
    for req, _ in _entries(name):
        (pin,) = req.specifier
        assert pin.operator == "==" and "*" not in pin.version, f"{name}: {req} is not exact"
        out[canonicalize_name(req.name)] = Version(pin.version)
    return out


@pytest.mark.parametrize("name", LOCKS)
def test_every_locked_file_has_a_hash(name: str) -> None:
    entries = _entries(name)
    assert entries
    for req, hashes in entries:
        assert req.url is None and hashes, f"{name}: {req}"
        assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", h) for h in hashes), f"{name}: {req}"


def test_the_lock_satisfies_pyproject() -> None:
    """After changing a range in pyproject.toml, run `make lock`."""
    doc = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = {
        "runtime": doc["project"]["dependencies"],
        "dev": doc["project"]["dependencies"] + doc["project"]["optional-dependencies"]["dev"],
        "build": doc["build-system"]["requires"],
    }
    env = dict(default_environment())
    for name, specs in declared.items():
        locked = _locked(name)
        for req in map(Requirement, specs):
            if req.marker is not None and not req.marker.evaluate(env):
                continue
            version = locked.get(canonicalize_name(req.name))
            assert version is not None, f"{name}.txt does not lock {req.name}"
            assert req.specifier.contains(version, prereleases=True), f"{name}: {req} != {version}"


def test_dev_and_runtime_agree() -> None:
    """CI must test the versions the gate runs."""
    dev = _locked("dev")
    assert {k: dev.get(k) for k in _locked("runtime")} == _locked("runtime")


@pytest.mark.parametrize("path", INSTALLERS, ids=lambda p: f"{p.parent.name}-{p.name}")
def test_every_install_uses_the_lock(path: Path) -> None:
    unlocked = _unlocked(path.read_text(encoding="utf-8"))
    if path.name == "lock.sh":  # it writes the lock and installs nothing
        unlocked = [c for c in unlocked if not c.startswith("compile ")]
    assert unlocked == [], path.name


LOCKED = "--require-hashes --only-binary :all:"


@pytest.mark.parametrize(
    "command",
    [
        "pip install requests",
        "pip  install requests",
        "pip --quiet install requests",
        "python -m pip install -U pip",
        '"$pip" install requests',
        "        run: pip3 install requests",
        f"pip install {LOCKED} -r estate/requirements.txt",  # the pull request's own file
        f"pip install {LOCKED} -r engine/requirements/runtime.txt -r estate/x.txt",
        "pip install --require-hashes -r requirements/runtime.txt",
        "pip install --require-hashes --only-binary numpy -r requirements/runtime.txt",
        f"pip install {LOCKED} --index-url https://x.invalid -r requirements/runtime.txt",
        "pip install --no-deps --no-build-isolation requests",
        "pip install --no-deps --no-build-isolation -e trusted",
        "pip install --no-deps -e .",  # an isolated build downloads an unlocked setuptools
        "pip install --no-deps https://x.invalid/evil.whl",
        f"true; pip install requests && pip install {LOCKED} -r requirements/runtime.txt",
        "pip install \\\n  requests",
        "uv sync",
        "uvx ruff",
        "pipx run zizmor",
    ],
)
def test_other_ways_to_install_are_refused(command: str) -> None:
    assert len(_unlocked(command)) == 1, _commands(command)


def test_the_installers_are_found() -> None:
    """The check above is empty for a file with no pip command, so name the ones that must have."""
    from_lock = {p.name for p in INSTALLERS if LOCKED in p.read_text(encoding="utf-8")}
    assert from_lock == {
        "Makefile",
        "SWEEP.md",
        "Dockerfile",
        "codex-cloud-install.sh",
        "ci.yml",
        "docs.yml",
        "release.yml",
        "emissiongate-gate.yml",
        "emissiongate-publish.yml",
    }
