"""The target branch is compared with what merging gives, whatever the history (ADR-0066)."""

from __future__ import annotations

import dataclasses
import json
import subprocess
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.core.consumer import ConfigError
from emissiongate.core.ledger import Ledger
from emissiongate.orchestrator.gate import Gate, GateRun, PlanFiles
from emissiongate.tools import gitrefs, tf
from emissiongate.tools.gitrefs import GitError

PROJECTS = "version: 1\nprojects:\n  - {dir: a}\n  - {dir: b}\n"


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
        file = self.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="\n")
        self("add", "-A")
        self("commit", "-q", "-m", name)
        return self("rev-parse", "HEAD")

    def objects(self) -> set[str]:
        return {p.as_posix() for p in (self.path / ".git" / "objects").rglob("*")}


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "estate")


@pytest.fixture(autouse=True)
def _nothing_is_planned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tf, "Workspace", None)


def _run(repo: Repo, tmp_path: Path, plans: PlanFiles | None = None) -> GateRun:
    settings = dataclasses.replace(load_settings(tmp_path, ci=True), runs_dir=tmp_path / "runs")
    return Gate(settings, repo.path, "main", "pr", config_from_base=True, plans=plans).run()


def _export(repo: Repo, tmp_path: Path) -> dict[str, str]:
    merged = gitrefs.merge(repo.path, "main", "pr", tmp_path / "objects")
    tree = gitrefs.export_tree(repo.path, merged, tmp_path / "out")
    return {f: (tmp_path / "out" / f).read_text(encoding="utf-8") for f in tree.files}


def _behind(repo: Repo) -> None:
    repo.commit("a.tf")
    repo("checkout", "-q", "-b", "pr")
    repo.commit("b.tf")
    repo("checkout", "-q", "main")
    repo.commit("c.tf")


def _conflict(repo: Repo) -> None:
    repo.commit("a.tf")
    repo("checkout", "-q", "-b", "pr")
    repo.commit("a.tf", "locals { x = 1 }\n")
    repo("checkout", "-q", "main")
    repo.commit("a.tf", "locals { x = 2 }\n")


def _conflict_settled_by_attributes(repo: Repo) -> None:
    """With `merge=union` git takes both sides, and says nothing of a conflict."""
    repo.commit("a.tf")
    repo("checkout", "-q", "-b", "pr")
    repo.commit(".gitattributes", "*.tf merge=union\n")
    repo.commit("a.tf", "locals { x = 1 }\n")
    repo("checkout", "-q", "main")
    repo.commit("a.tf", "locals { x = 2 }\n")
    repo("checkout", "-q", "pr")  # as in a checkout of the pull request


def _unrelated(repo: Repo) -> None:
    repo.commit("a.tf")
    repo("checkout", "-q", "--orphan", "pr")
    repo.commit("b.tf")


def test_what_others_merged_is_in_it_and_the_repository_is_only_read(
    repo: Repo, tmp_path: Path
) -> None:
    repo.commit("a.tf", "".join(f"# {n}\n" for n in range(9)))
    repo("checkout", "-q", "-b", "pr")
    head = repo.commit("a.tf", "# mine\n" + "".join(f"# {n}\n" for n in range(1, 9)))
    repo("checkout", "-q", "main")
    repo.commit("a.tf", "".join(f"# {n}\n" for n in range(8)) + "# theirs\n")
    repo.commit("others.tf")
    before = repo.objects()
    files = _export(repo, tmp_path)
    assert files["a.tf"] == "# mine\n" + "".join(f"# {n}\n" for n in range(1, 8)) + "# theirs\n"
    assert set(files) == {"a.tf", "others.tf"}
    merged = gitrefs.merge(repo.path, "main", "pr", tmp_path / "again")
    assert gitrefs.changed(repo.path, "main", merged) == ["a.tf"]
    assert repo.objects() == before and repo("rev-parse", "pr") == head


def test_a_branch_that_has_the_target_is_taken_as_it_is(repo: Repo, tmp_path: Path) -> None:
    repo.commit("a.tf")
    repo("checkout", "-q", "-b", "pr")
    head = repo.commit("b.tf")
    assert gitrefs.merge(repo.path, "main", "pr", tmp_path / "o") == gitrefs.Merged(head)
    assert not (tmp_path / "o").exists()


def test_a_change_that_the_target_already_has_counts_for_nothing(
    repo: Repo, tmp_path: Path
) -> None:
    """An author can start from an old commit and copy a decrease that others have merged since.
    Compared with where the branch began, it would hide an increase."""
    repo.commit("big.tf", "# 40 machines\n")
    repo("checkout", "-q", "-b", "pr")
    repo.commit("big.tf", "# 1 machine\n")
    repo.commit("mine.tf", "# 30 machines\n")
    repo("checkout", "-q", "main")
    repo.commit("big.tf", "# 1 machine\n")
    merged = gitrefs.merge(repo.path, "main", "pr", tmp_path / "o")
    assert gitrefs.changed(repo.path, "main", merged) == ["mine.tf"]


def test_branches_that_were_merged_into_each_other(repo: Repo, tmp_path: Path) -> None:
    """There are two commits where they could have parted. Merging gives one result all the same."""
    repo.commit("a.tf")
    repo("checkout", "-q", "-b", "pr")
    one = repo.commit("b.tf")
    repo("checkout", "-q", "main")
    two = repo.commit("c.tf")
    repo("merge", "-q", "--no-edit", one)
    repo("checkout", "-q", "pr")
    repo("merge", "-q", "--no-edit", two)
    repo.commit("mine.tf")
    merged = gitrefs.merge(repo.path, "main", "pr", tmp_path / "o")
    assert gitrefs.changed(repo.path, "main", merged) == ["mine.tf"]


def test_the_result_names_the_two_commits_and_the_rules_are_the_targets(
    repo: Repo, tmp_path: Path
) -> None:
    repo.commit("main.tf")
    repo("checkout", "-q", "-b", "pr")
    head = repo.commit("leak.tf", 'data "http" "x" {}\n')
    repo("checkout", "-q", "main")
    now = repo.commit(".emissiongate/config.yml", "version: 1\ngate: {ack_kg_co2e_yr: 30}\n")
    run = _run(repo, tmp_path)
    assert (run.result.base_sha, run.result.head_sha) == (now, head)
    assert run.result.reason_code == "unsafe_configuration"
    assert '"ack_kg_co2e_yr": 30' in (run.run_dir / "inputs.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("history", [_conflict, _conflict_settled_by_attributes, _unrelated])
def test_what_cannot_be_merged_has_no_figure(repo: Repo, tmp_path: Path, history) -> None:
    history(repo)
    with pytest.raises(GitError):
        gitrefs.merge(repo.path, "main", "pr", tmp_path / "o")
    run = _run(repo, tmp_path)
    assert (run.result.status, run.result.reason_code) == ("not_evaluated", "not_mergeable")
    assert "what merging this gives" in (run.comment or "")


def test_a_part_of_the_history_is_not_enough(repo: Repo, tmp_path: Path) -> None:
    _behind(repo)
    part = tmp_path / "part"
    url = repo.path.as_uri()
    subprocess.run(
        ["git", "clone", "-q", "--depth=1", "--no-single-branch", url, str(part)], check=True
    )
    with pytest.raises(GitError, match="fetch-depth: 0"):
        gitrefs.merge(part, "origin/main", "origin/pr", tmp_path / "o")


def _plan(tmp_path: Path) -> PlanFiles:
    folder = tmp_path / "plans"
    folder.mkdir()
    doc = {"format_version": "1.2", "terraform_version": "1.9.0", "resource_changes": []}
    (folder / "a.json").write_text(json.dumps(doc), encoding="utf-8")
    return PlanFiles(plan=folder)


def test_with_given_plans_a_project_without_one_is_still_found(repo: Repo, tmp_path: Path) -> None:
    """`b` changed and has no plan. The branch is behind, and that must not hide it."""
    for name in ("a/main.tf", "b/main.tf"):
        repo.commit(name)
    repo.commit(".emissiongate/config.yml", PROJECTS)
    repo("checkout", "-q", "-b", "pr")
    repo.commit("b/main.tf", "locals { x = 1 }\n")
    repo("checkout", "-q", "main")
    repo.commit("a/main.tf", "locals { x = 1 }\n")
    result = _run(repo, tmp_path, _plan(tmp_path)).result
    assert {p.name: p.reason_code for p in result.projects}["b"] == "plan_missing"


def test_given_plans_do_not_help_a_branch_that_cannot_be_merged(repo: Repo, tmp_path: Path) -> None:
    repo.commit(".emissiongate/config.yml", PROJECTS)
    _conflict(repo)
    result = _run(repo, tmp_path, _plan(tmp_path)).result
    assert (result.status, result.reason_code) == ("not_evaluated", "not_mergeable")


def test_a_single_plan_does_not_help_it_either(repo: Repo, tmp_path: Path) -> None:
    """No list of projects, so nothing but the merge can tell. The ledger says what was tried."""
    _conflict(repo)
    run = _run(repo, tmp_path, PlanFiles(plan=_plan(tmp_path).plan / "a.json"))
    assert (run.result.status, run.result.reason_code) == ("not_evaluated", "not_mergeable")
    events = Ledger(run.run_dir / "ledger.sqlite", run.run_dir.name, lambda: None).events()
    (tried,) = [e for e in events if e.tool == "git.merge_tree"]
    assert tried.kind == "error" and "conflicts" in tried.detail["reason"]
    assert tried.detail["head"] == repo("rev-parse", "pr")


def test_a_plan_with_a_part_of_the_history_says_so(repo: Repo, tmp_path: Path) -> None:
    _behind(repo)
    part = tmp_path / "part"
    cmd = ["git", "clone", "-q", "--depth=1", "--no-single-branch", repo.path.as_uri(), str(part)]
    subprocess.run(cmd, check=True)
    settings = dataclasses.replace(load_settings(tmp_path, ci=True), runs_dir=tmp_path / "runs")
    plans = PlanFiles(plan=_plan(tmp_path).plan / "a.json")
    gate = Gate(settings, part, "origin/main", "origin/pr", config_from_base=True, plans=plans)
    run = gate.run()
    assert run.result.reason_code is None
    assert any("a part of the history" in n for n in run.notes)


def test_a_base_that_is_not_there_gives_no_figure(repo: Repo, tmp_path: Path) -> None:
    """As with a checkout of one branch only."""
    _behind(repo)
    settings = dataclasses.replace(load_settings(tmp_path, ci=True), runs_dir=tmp_path / "runs")
    with pytest.raises(ConfigError, match="no commit refs/remotes/origin/main"):
        Gate(settings, repo.path, "refs/remotes/origin/main", "pr", config_from_base=True).run()
