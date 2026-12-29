"""What others merged after a branch began is no part of its change and hides none (ADR-0066)."""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.orchestrator.gate import Gate, GateRun
from emissiongate.tools import gitrefs, tf
from emissiongate.tools.gitrefs import GitError


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir()
        self("init", "-q", "-b", "main")

    def __call__(self, *args: str) -> str:
        who = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")
        cmd = ["git", "-C", str(self.path), *who, *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name: str, text: str = "locals {}\n") -> str:
        (self.path / name).write_text(text, encoding="utf-8")
        self("add", "-A")
        self("commit", "-q", "-m", name)
        return self("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "estate")


def _run(repo: Repo, tmp_path: Path) -> GateRun:
    settings = dataclasses.replace(load_settings(tmp_path, ci=True), runs_dir=tmp_path / "runs")
    return Gate(settings, repo.path, "main", "pr", config_from_base=True).run()


def _crossed(repo: Repo) -> None:
    """Each branch has merged the other's first commit: two commits where they could have parted."""
    repo.commit("a.tf")
    repo("checkout", "-q", "-b", "pr")
    one = repo.commit("b.tf")
    repo("checkout", "-q", "main")
    two = repo.commit("c.tf")
    repo("merge", "-q", "--no-edit", one)
    repo("checkout", "-q", "pr")
    repo("merge", "-q", "--no-edit", two)


def _unrelated(repo: Repo) -> None:
    repo.commit("a.tf")
    repo("checkout", "-q", "--orphan", "pr")
    repo.commit("b.tf")


def test_the_target_is_read_where_the_branch_began(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The code from there, and the configuration from the target as it is now: its rules may have
    become stricter since."""
    monkeypatch.setattr(tf, "Workspace", None)  # the change is not planned, so no tofu
    began = repo.commit("main.tf")
    repo("checkout", "-q", "-b", "pr")
    repo.commit("leak.tf", 'data "http" "x" {}\n')
    repo("checkout", "-q", "main")
    (repo.path / ".emissiongate").mkdir()
    now = repo.commit(".emissiongate/config.yml", "version: 1\ngate: {ack_kg_co2e_yr: 30}\n")
    run = _run(repo, tmp_path)
    assert run.result.base_sha == began != now
    assert '"ack_kg_co2e_yr": 30' in (run.run_dir / "inputs.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("history", [_crossed, _unrelated])
def test_without_one_certain_commit_there_is_no_figure(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history
) -> None:
    monkeypatch.setattr(tf, "Workspace", None)
    history(repo)
    with pytest.raises(GitError):
        gitrefs.merge_base(repo.path, "main", "pr")
    run = _run(repo, tmp_path)
    assert (run.result.status, run.result.reason_code) == ("not_evaluated", "base_unknown")
    assert "where the branch began" in (run.comment or "")


def test_merging_the_target_makes_it_certain_again(repo: Repo) -> None:
    """What the message says to do."""
    _crossed(repo)
    repo("merge", "-q", "--no-edit", "main")
    assert gitrefs.merge_base(repo.path, "main", "pr") == repo("rev-parse", "main")
