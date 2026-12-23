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
    ROOT / "scripts" / "codex-cloud-install.sh",
    *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
    *sorted((ROOT / "estate-repo" / ".github" / "workflows").glob("*.yml")),
]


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
    """A pip command either installs from a hash-locked file, or installs our own code with no
    dependencies and no isolated build (which would download an unpinned setuptools)."""
    text = path.read_text(encoding="utf-8").replace("\\\n", " ")
    commands = [
        ln.strip() for ln in text.splitlines() if re.search(r"pip\S* (install|wheel)\b", ln)
    ]
    for command in commands:
        if command.startswith("#"):
            continue
        if "--require-hashes" in command:
            files = re.findall(r"-r (\S+)", command)
            assert (files and "--only-binary" in command) or "--no-deps" in command, command
            assert not re.search(r"\s-U\b|--upgrade", command), command
        else:
            assert "--no-deps" in command, f"{path.name}: {command}"
            builds = not command.endswith(".whl")
            assert not builds or "--no-build-isolation" in command, f"{path.name}: {command}"


def test_the_installers_are_found() -> None:
    """The check above is empty for a file with no pip command, so name the ones that must have."""
    with_pip = {p.name for p in INSTALLERS if "--require-hashes" in p.read_text(encoding="utf-8")}
    assert with_pip >= {
        "Makefile",
        "codex-cloud-install.sh",
        "ci.yml",
        "emissiongate-gate.yml",
        "emissiongate-publish.yml",
    }
