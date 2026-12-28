"""What a release is made of, and which image the Action trusts (ADR-0035, THREAT_MODEL B2.9)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
DIGEST = "sha256:" + "a" * 64
PUBLISHED = f"ghcr.io/o/r@{DIGEST}"


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A small copy with everything the release scripts read, whose image.lock fits."""
    root = tmp_path / "repo"
    for d in ("scripts", "requirements"):
        shutil.copytree(ROOT / d, root / d)
    (root / "src" / "emissiongate").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "third_party").mkdir()
    for f in ("Dockerfile", ".dockerignore", "pyproject.toml", "README.md", "LICENSE", "NOTICE"):
        shutil.copy(ROOT / f, root / f)
    shutil.copy(ROOT / "THIRD_PARTY.md", root)
    write(root, "third_party/go-notices.txt", "notices\n")
    write(root, "pyproject.toml", 'name = "emissiongate"\nversion = "1.2.3"\n')
    write(root, "src/emissiongate/__init__.py", '__version__ = "1.2.3"\n')
    write(root, "CHANGELOG.md", "# C\n\n## [1.2.3]\n\n- new\n\n## [1.2.2]\n\n- old\n")
    lock(root)
    return root


def write(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8", newline="\n")


def lock(root: Path, image: str = PUBLISHED) -> None:
    write(root, "image.lock", f"# comment\ninputs {inputs(root)}\nimage {image}\n")


def bash(root: Path, command: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", command],
        cwd=root,
        env=os.environ | env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def inputs(root: Path) -> str:
    out = bash(root, "bash scripts/image_inputs.sh")
    assert re.fullmatch(r"[0-9a-f]{64}\n", out.stdout), out.stderr
    return out.stdout.strip()


@pytest.mark.parametrize(
    "name",
    [
        "Dockerfile",
        ".dockerignore",
        "src/emissiongate/new.py",
        "requirements/runtime.txt",
        "LICENSE",
    ],
)
def test_the_hash_covers_what_the_image_is_built_from(repo: Path, name: str) -> None:
    before = inputs(repo)
    path = repo / name
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    write(repo, name, old + "# x\n")
    assert inputs(repo) != before


def test_the_hash_ignores_the_rest(repo: Path) -> None:
    before = inputs(repo)
    write(repo, "docs/x.md", "x")
    (repo / "src" / "emissiongate" / "__pycache__").mkdir()
    write(repo, "src/emissiongate/__pycache__/a.pyc", "x")
    assert inputs(repo) == before
    # every line of the allowlist is one the script understands: a plain path that exists
    for line in _text(".dockerignore").splitlines():
        if line.startswith("!"):
            assert re.fullmatch(r"![\w./-]+", line) and (ROOT / line[1:]).exists()


def _image(
    root: Path, image: str = "", pull: str = "true", label: str = "$(bash scripts/image_inputs.sh)"
) -> tuple[int, str, list[str]]:
    """The Action's `image` function with a `docker` that records what it is asked."""
    script = _text("scripts/action.sh")
    function = re.search(r"^image\(\) \{.*?^\}", script, re.M | re.S).group(0)  # type: ignore[union-attr]
    stub = (
        'docker() { echo "$*" >> calls; '
        f'case "$1" in pull) {pull} ;; image) echo "{label}" ;; *) echo sha256:built ;; esac; }}\n'
        'fail() { echo "$*" >&2; exit 1; }\nhere="$PWD/scripts"\nset -euo pipefail\n'
    )
    (root / "calls").unlink(missing_ok=True)
    out = bash(root, stub + function + '\nimg="$(image)"; echo "$img"', IMAGE=image)
    calls = (root / "calls").read_text().splitlines() if (root / "calls").exists() else []
    return out.returncode, out.stdout.strip(), [c.split()[0] for c in calls]


def test_the_action_uses_the_published_image_only_for_the_same_files(repo: Path) -> None:
    assert _image(repo) == (0, PUBLISHED, ["pull", "image"])
    assert _image(repo, pull="false") == (0, "sha256:built", ["pull", "build"])  # still private
    # the digest of an older image, beside the right hash
    assert _image(repo, label="0" * 64) == (0, "sha256:built", ["pull", "image", "build"])
    assert _image(repo, label="") == (0, "sha256:built", ["pull", "image", "build"])
    assert _image(repo, image="build") == (0, "sha256:built", ["build"])
    assert _image(repo, image=f"x@{DIGEST}") == (0, f"x@{DIGEST}", [])
    lock(repo, "ghcr.io/o/r:latest")
    assert _image(repo)[0] != 0  # a tag can be moved
    lock(repo)
    write(repo, "src/emissiongate/__init__.py", '__version__ = "1.2.4"\n')
    assert _image(repo) == (0, "sha256:built", ["build"])
    write(repo, "image.lock", "# nothing published yet\n")
    assert _image(repo) == (0, "sha256:built", ["build"])


def _check(root: Path, tag: str = "v1.2.3") -> subprocess.CompletedProcess[str]:
    return bash(root, f"bash scripts/release_check.sh {tag} notes.md")


def test_a_release_needs_parts_that_agree(repo: Path) -> None:
    ok = _check(repo)
    assert (ok.returncode, ok.stdout.strip()) == (0, PUBLISHED), ok.stderr
    assert (repo / "notes.md").read_text().strip() == "- new"
    assert _check(repo, "v1.2.2").returncode != 0
    assert _check(repo, "1.2.3").returncode != 0
    for name, text, why in [
        ("CHANGELOG.md", "## [1.2.3]\n\n## [1.2.2]\n- old\n", "CHANGELOG.md"),
        ("CHANGELOG.md", "## [Unreleased]\n- x\n\n## [1.2.3]\n- new\n", "no version yet"),
        ("src/emissiongate/__init__.py", '__version__ = "1.2.4"\n', "__init__.py"),
        ("Dockerfile", "FROM scratch\n", "image.lock"),
        ("image.lock", "", "image.lock"),
        ("image.lock", f"inputs {inputs(repo)}\nimage ghcr.io/o/r:1.2.3\n", "digest"),
    ]:
        old = (repo / name).read_text(encoding="utf-8")
        write(repo, name, text)
        out = _check(repo)
        assert out.returncode != 0 and why in out.stderr, (name, out.stderr)
        write(repo, name, old)


def test_the_version_and_the_changelog_agree_here() -> None:
    version = re.search(r'^version = "(.+)"$', _text("pyproject.toml"), re.M).group(1)  # type: ignore[union-attr]
    assert f'__version__ = "{version}"' in _text("src/emissiongate/__init__.py")
    sections = re.findall(r"^## \[(.+?)\]", _text("CHANGELOG.md"), re.M)
    assert next(s for s in sections if s != "Unreleased") == version
    assert "Unreleased" not in sections[1:]  # changes since then, which release_check.sh refuses


def _jobs(name: str) -> dict:
    workflow = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert workflow["permissions"] == {}
    return workflow["jobs"]


def test_only_main_publishes_an_image_and_it_is_the_one_that_was_tested() -> None:
    jobs = _jobs("image.yml")
    assert jobs["build"]["if"] == "github.ref == 'refs/heads/main'"
    assert jobs["inspect"]["needs"] == "build" and jobs["push"]["needs"] == ["build", "inspect"]
    assert jobs["index"]["needs"] == "push"
    runs = {name: "\n".join(s.get("run", "") for s in job["steps"]) for name, job in jobs.items()}
    build, push = runs["build"], runs["push"]
    order = [build.index(x) for x in ("docker build", "check_image.sh", "docker save", "sha256sum")]
    assert order == sorted(order)
    # built once: the only other build is the image with the source code, which is loaded first
    assert [r.count("docker build ") for r in runs.values()] == [1, 1, 0, 0]
    steps = ("sources.tar.zst", "sha256sum --check", 'image.tar.zst" | docker load', "docker push")
    order = [push.index(x) for x in steps]
    assert order == sorted(order)
    for name in ("inspect", "push"):  # an artifact can be replaced, the output of a job cannot
        assert jobs[name]["env"]["SHA256"] == "${{ needs.build.outputs[matrix.arch] }}"
    assert "artifact" not in str(jobs["index"]["steps"])


def test_nothing_from_elsewhere_runs_beside_the_signing_identity() -> None:
    jobs = _jobs("image.yml")
    assert jobs["build"]["permissions"] == jobs["inspect"]["permissions"] == {"contents": "read"}
    signing = {name for name, job in jobs.items() if "id-token" in job["permissions"]}
    assert signing == {"push", "index"}
    push = "\n".join(s.get("run", "") for s in jobs["push"]["steps"])
    assert "scripts/" not in push and "docker run" not in push and "docker build " not in push
    index = "\n".join(s.get("run", "") for s in jobs["index"]["steps"])
    scripts = set(re.findall(r"scripts/\w+\.sh", index))
    assert scripts == {"scripts/release_tools.sh", "scripts/image_inputs.sh"}  # cosign, by hash
    assert "secrets." not in _text(".github/workflows/image.yml")


def test_a_release_checks_first_and_each_job_can_do_only_its_part() -> None:
    jobs = _jobs("release.yml")
    assert "write" not in jobs["check"]["permissions"].values()
    assert jobs["package"]["needs"] == "check" and "package" in jobs["publish"]["needs"]
    assert jobs["pypi"]["needs"] == "publish" and jobs["pypi"]["if"] == "vars.PYPI == 'true'"
    assert "contents" not in {k for k, v in jobs["package"]["permissions"].items() if v == "write"}
    assert "id-token" not in jobs["publish"]["permissions"]
    check = "\n".join(s.get("run", "") for s in jobs["check"]["steps"])
    for part in (
        "scripts/release_check.sh",
        "merge-base --is-ancestor",
        "for workflow in ci.yml security.yml",
        "gh attestation verify",
        "--signer-workflow",
        "--source-ref refs/heads/main",
    ):
        assert part in check
    text = _text(".github/workflows/release.yml")
    assert text.count("gh attestation verify") == text.count("--source-ref refs/heads/main") == 2
    # the same label where it is written and where it is compared
    image = yaml.safe_load(_text(".github/workflows/image.yml"))
    label = image["env"]["LABEL"]
    assert label in check and label in _text("scripts/action.sh")
    build = next(s["run"] for s in image["jobs"]["build"]["steps"] if s.get("name") == "Build")
    assert '--label "$LABEL=$(scripts/image_inputs.sh)"' in build
    assert "secrets." not in _text(".github/workflows/release.yml")


def test_downloaded_release_tools_are_checked_before_they_run() -> None:
    script = _text("scripts/release_tools.sh")
    assert len(re.findall(r"_sha=[0-9a-f]{64}\b", script)) == 4
    assert script.index("sha256sum --check") < script.index("tar -xzf") < script.index("chmod")
