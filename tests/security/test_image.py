"""The container image takes only pinned inputs and drops what it does not need (ADR-0028,
THREAT_MODEL B2.6). Static checks; `scripts/check_image.sh` runs the built image in CI."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet

from emissiongate.config import PACKAGE_DATA

ROOT = Path(__file__).resolve().parents[2]


def _instructions() -> list[tuple[str, str]]:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    joined = re.sub(r"\\\n\s*", " ", text)
    pairs = [ln.split(None, 1) for ln in joined.splitlines() if ln.strip()]
    return [(name.upper(), " ".join(rest.split())) for name, rest in pairs]


STEPS = _instructions()


def test_the_base_image_is_pinned_by_digest() -> None:
    stages: set[str] = set()
    external = []
    for value in (v for k, v in STEPS if k == "FROM"):
        image, *rest = value.split()
        if image not in stages and image != "fetch-${TARGETARCH}":
            external.append(image)
        if rest:
            stages.add(rest[1])
    assert len(external) == 1 and re.fullmatch(r"python:[\w.-]+@sha256:[0-9a-f]{64}", external[0])
    assert {"fetch-amd64", "fetch-arm64"} <= stages


def test_no_build_frontend_is_downloaded() -> None:
    """`# syntax=` fetches the program that interprets every other line, by a mutable tag."""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert not re.search(r"^#\s*(syntax|escape|check)\s*=", text, re.M | re.I)


def test_nothing_comes_from_another_image() -> None:
    stages = {v.split()[-1] for k, v in STEPS if k == "FROM" and " AS " in v}
    sources = {m for _, v in STEPS for m in re.findall(r"\bfrom=([^\s,]+)", v)}
    assert sources == {"tools", "engine"} and sources <= stages
    installs = [v for _, v in STEPS if "apt-get install" in v]
    assert len(installs) == 1
    assert re.search(r"apt-get install -y -qq --no-install-recommends git &&", installs[0])


def test_git_trusts_only_the_checkout_mount() -> None:
    (run,) = [v for k, v in STEPS if k == "RUN" and "git config" in v]
    assert re.findall(r"safe\.directory (\S+)", run) == ["/estate", "/src"]


def test_every_download_is_checked_by_sha256() -> None:
    adds = [v for k, v in STEPS if k == "ADD"]
    pinned = re.compile(r"--checksum=sha256:([0-9a-f]{64}) (https://github\.com/opentofu/\S+) \S+")
    found = [pinned.fullmatch(a) for a in adds]
    assert len(adds) == 4 and all(found)
    assert len({m.group(1) for m in found if m}) == 4  # no digest pasted twice
    for arch in ("amd64", "arm64"):
        assert sum(m.group(2).endswith(f"linux_{arch}.zip") for m in found if m) == 2
    for name, value in STEPS:
        if name == "RUN":
            assert not re.search(r"\b(curl|wget|git clone)\b|https?://", value), value


def test_versions_agree_and_satisfy_the_provider_constraint() -> None:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    providers = set(re.findall(r"terraform-provider-aws_([\d.]+)_linux", text))
    providers |= set(re.findall(r"hashicorp/aws/([\d.]+)/linux", text))
    tofu = set(re.findall(r"tofu_([\d.]+)_linux", text)) | set(
        re.findall(r"/v([\d.]+)/tofu_", text)
    )
    assert len(providers) == 1 and len(tofu) == 1
    versions_tf = (PACKAGE_DATA / "tofu" / "versions.tf").read_text(encoding="utf-8")
    major, minor = re.search(r'version\s*=\s*"~> (\d+)\.(\d+)"', versions_tf).groups()  # type: ignore[union-attr]
    assert SpecifierSet(f">={major}.{minor},<{int(major) + 1}").contains(providers.pop())
    required = re.search(r'required_version = "([^"]+)"', versions_tf)
    assert required and SpecifierSet(required.group(1)).contains(tofu.pop())


def test_the_image_runs_as_a_non_root_user_without_pip() -> None:
    final = STEPS[max(i for i, (k, _) in enumerate(STEPS) if k == "FROM") :]
    users = [v for k, v in final if k == "USER"]
    assert users == ["65532:65532"] and final[-1][0] == "CMD"
    assert not any(k in ("RUN", "COPY") for k, _ in final[final.index(("USER", users[0])) :])
    assert any("pip uninstall -y -q pip" in v for k, v in final if k == "RUN")


def test_the_build_context_is_an_allowlist() -> None:
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    rules = [ln for ln in lines if ln and not ln.startswith("#")]
    allowed = {r for r in rules if r.startswith("!")}
    assert rules[0] == "*"
    assert allowed == {
        "!src/",
        "!requirements/",
        "!pyproject.toml",
        "!README.md",
        "!LICENSE",
        "!NOTICE",
        "!THIRD_PARTY.md",
        "!third_party/",
    }


@pytest.mark.parametrize("name", sorted(p.name for p in (ROOT / "scripts").glob("*.sh")))
def test_the_scripts_and_the_scripts_inside_them_parse(name: str) -> None:
    """`bash -n` does not look inside a quoted script that a container will run."""
    text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    quoted = re.findall(r"(?:-euc |=)'\n(.*?)\n'\n", text, re.S)
    assert len(quoted) == {"check_image.sh": 2, "image_sources.sh": 1}.get(name, 0)
    for script in (text, *quoted):
        proc = subprocess.run(["bash", "-n"], input=script.encode(), capture_output=True)
        assert proc.returncode == 0, proc.stderr.decode()


def test_ci_runs_the_image_with_every_restriction() -> None:
    script = (ROOT / "scripts" / "check_image.sh").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in script.splitlines() if not ln.lstrip().startswith("#"))
    code = code.replace("\\\n", " ")
    start = code.index("locked=(")
    locked = " ".join(code[start : code.index(")", start)].split())
    for flag in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
    ):
        assert flag in locked, flag
    runs = [ln for ln in code.splitlines() if "docker run" in ln]
    unrestricted = [ln for ln in runs if '"${locked[@]}"' not in ln]
    assert len(runs) == 8 and len(unrestricted) == 1  # the negative control
    assert "$restrictions" in unrestricted[0]
    outside = code.replace(code[start : code.index(")", start)], "")
    assert not re.search(r"--(privileged|cap-add|network|pid|ipc|userns)\b|seccomp", outside)
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "run: scripts/check_image.sh emissiongate:ci" in ci and "ubuntu-24.04-arm" in ci
