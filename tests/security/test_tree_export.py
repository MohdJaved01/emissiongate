"""E1 faithful tree export: the gate plans exactly the commit's tree, nothing more or less."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.orchestrator.gate import Gate
from emissiongate.tools import gitrefs, tf

ROOT = Path(__file__).resolve().parents[2]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-b", "main", "-q")
    _git(r, "config", "user.email", "test@example.invalid")
    _git(r, "config", "user.name", "sec-test")
    _git(r, "config", "core.symlinks", "true")
    return r


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def test_gitattributes_cannot_hide_or_rewrite_files(repo: Path, tmp_path: Path) -> None:
    # `git archive` would drop gpu_fleet.tf (export-ignore) and expand $Format$ (export-subst),
    # so the gate would plan a different configuration from the one being merged.
    (repo / ".gitattributes").write_text("gpu_fleet.tf export-ignore\nsubst.tf export-subst\n")
    (repo / "gpu_fleet.tf").write_text('resource "aws_instance" "gpu" {}\n')
    (repo / "subst.tf").write_text("# $Format:%H$\n")
    (repo / "modules" / "m").mkdir(parents=True)
    (repo / "modules" / "m" / "main.tf").write_text("# module\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    out = gitrefs.export_tree(repo, "HEAD", tmp_path / "out")
    assert out.refused == []
    assert _files(tmp_path / "out") == {
        ".gitattributes",
        "gpu_fleet.tf",
        "subst.tf",
        "modules/m/main.tf",
    }
    assert (tmp_path / "out" / "subst.tf").read_text() == "# $Format:%H$\n"
    assert out.sha == gitrefs.rev_parse(repo, "HEAD")


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinks_are_refused_not_followed(repo: Path, tmp_path: Path) -> None:
    (repo / "main.tf").write_text("# ok\n")
    (repo / "leak.tf").symlink_to("/proc/self/environ")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    out = gitrefs.export_tree(repo, "HEAD", tmp_path / "out")
    assert any("leak.tf" in r and "symlink" in r for r in out.refused)
    assert not (tmp_path / "out" / "leak.tf").exists()


def test_symlink_entries_are_refused_on_any_platform(repo: Path, tmp_path: Path) -> None:
    """Write a symlink entry straight into the index, so the test runs without OS symlinks."""
    (repo / "main.tf").write_text("# ok\n")
    blob = (
        subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
            input=b"/proc/self/environ",
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    _git(repo, "add", "main.tf")
    _git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},leak.tf")
    _git(repo, "commit", "-q", "-m", "c")
    out = gitrefs.export_tree(repo, "HEAD", tmp_path / "out")
    assert any("leak.tf" in r and "symlink" in r for r in out.refused)
    assert _files(tmp_path / "out") == {"main.tf"}


def test_submodules_are_refused(repo: Path, tmp_path: Path) -> None:
    (repo / "main.tf").write_text("# ok\n")
    _git(repo, "add", "main.tf")
    _git(
        repo,
        "update-index",
        "--add",
        "--cacheinfo",
        "160000,1111111111111111111111111111111111111111,vendor",
    )
    _git(repo, "commit", "-q", "-m", "c")
    out = gitrefs.export_tree(repo, "HEAD", tmp_path / "out")
    assert any("vendor" in r and "submodule" in r for r in out.refused)


def _index_symlink(repo: Path) -> None:
    proc = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input=b"/proc/self/environ",
        capture_output=True,
        check=True,
    )
    blob = proc.stdout.decode().strip()
    _git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},leak.tpl")


def _index_data_source(repo: Path) -> None:
    (repo / "leak.tf").write_text('data "http" "x" {}\n', encoding="utf-8")
    _git(repo, "add", "leak.tf")


@pytest.mark.parametrize("plant", [_index_symlink, _index_data_source])
def test_the_gate_never_plans_a_refused_tree(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plant
) -> None:
    """The gate acts on what the export and the screen refuse: no tofu workspace is made."""

    def no_workspace(*_args: object) -> None:
        raise AssertionError("tofu was given a refused tree")

    monkeypatch.setattr(tf, "Workspace", no_workspace)
    (repo / "main.tf").write_text("locals {}\n", encoding="utf-8")
    _git(repo, "add", "main.tf")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    plant(repo)
    _git(repo, "commit", "-q", "-m", "pr")
    settings = dataclasses.replace(load_settings(ROOT, ci=True), runs_dir=tmp_path / "runs")
    run = Gate(settings, repo, "main", "pr").run()
    assert run.result.status == "not_evaluated"
    assert "leak" in (run.comment or "") and "safety" in (run.comment or "")


def test_a_planted_bare_repository_is_never_used(repo: Path, tmp_path: Path) -> None:
    """A PR commits a directory that git would take for a repository, whose config runs a command
    when an object is missing. The engine, pointed at that directory, must refuse it."""
    proof = tmp_path / "ran"
    plant = repo / "infra"
    for name in ("objects", "refs"):
        (plant / name).mkdir(parents=True)
    (plant / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8", newline="\n")
    (plant / "config").write_text(
        "[core]\n\trepositoryformatversion = 1\n\tbare = true\n"
        "[extensions]\n\tpartialClone = evil\n"
        '[remote "evil"]\n\turl = .\n\tpromisor = true\n'
        f"\tuploadpack = \"touch '{proof.as_posix()}'; false\"\n",
        encoding="utf-8",
        newline="\n",
    )
    missing = "1" * 40
    subprocess.run(["git", "-C", str(plant), "cat-file", "-t", missing], capture_output=True)
    assert proof.exists(), "the plant does not work, so this test proves nothing"
    proof.unlink()
    for read in (
        lambda: gitrefs._git(plant, "cat-file", "-t", missing),
        lambda: gitrefs.rev_parse(plant, missing),
        lambda: gitrefs.export_tree(plant, missing, tmp_path / "out"),
    ):
        # refused as a repository, not merely unable to find the object
        with pytest.raises(gitrefs.GitError, match="cannot use bare repository"):
            read()
        assert not proof.exists()


def test_every_git_call_is_hardened(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second line of defence, for a git too old for safe.bareRepository (before 2.38)."""
    seen: list[tuple[list[str], dict[str, str]]] = []

    def record(argv: list[str], **kw) -> subprocess.CompletedProcess[bytes]:
        seen.append((argv, kw["env"]))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(gitrefs.subprocess, "run", record)
    gitrefs._git(repo, "status")
    ((argv, env),) = seen
    before = argv[1 : argv.index("-C")]
    settings = dict(v.split("=", 1) for v in before[1::2])
    assert set(before[::2]) == {"-c"} and argv[argv.index("-C") + 1 :] == [str(repo), "status"]
    assert settings["safe.bareRepository"] == "explicit"
    assert settings["protocol.allow"] == "never" and settings["core.fsmonitor"] == "false"
    assert settings["core.hooksPath"] == os.devnull
    assert env["GIT_NO_LAZY_FETCH"] == "1"


@pytest.mark.parametrize("kind", ["120000", "160000"], ids=["symlink", "submodule"])
@pytest.mark.parametrize("folder", ["", "envs/prod", "a: b"])
def test_a_project_replaced_by_a_link_is_not_a_project_removed(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, folder: str
) -> None:
    """It would show as a saving, and hide whatever the link brings."""
    if ":" in folder and os.name == "nt":
        pytest.skip("Windows has no such file name")
    monkeypatch.setattr(tf, "Workspace", lambda *_a, **_k: pytest.fail("it was planned"))
    path = f"{folder}/main.tf" if folder else "main.tf"
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    text = 'provider "aws" {\n  region = "eu-west-1"\n}\n'
    (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    if kind == "120000":
        done = subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
            input=b"elsewhere.tf",
            capture_output=True,
            check=True,
        )
        entry, blob = path, done.stdout.decode().strip()
    else:
        entry, blob = folder or "main.tf", "1" * 40
    _git(repo, "rm", "-q", "--cached", path)
    _git(repo, "update-index", "--add", "--cacheinfo", f"{kind},{blob},{entry}")
    _git(repo, "commit", "-q", "-m", "head")
    settings = dataclasses.replace(load_settings(ROOT), cwd=ROOT, runs_dir=tmp_path / "runs")
    run = Gate(settings, repo, "HEAD~1", "HEAD").run()
    assert run.result.status == "not_evaluated" and run.result.projections == []
