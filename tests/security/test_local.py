"""`gate --local`: what would be pushed, compared from trusted inputs only (ADR-0034)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.orchestrator import local
from emissiongate.tools import gitrefs, tf
from emissiongate.tools.gitrefs import GitError

ROOT = Path(__file__).resolve().parents[2]
SCREENED = 'data "http" "x" {}\n'  # refused before any plan, so these tests need no tofu


def git(repo: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo), *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, **files: str) -> str:
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "c")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("PRE_COMMIT_TO_REF", "EG_RUNS_DIR", "EG_DATA_DIR", "EG_TOFU_PLUGIN_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(local, "folder", lambda: tmp_path / "home")
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "user.name", "local-test")
    return path


def run(repo: Path, *args: str) -> tuple[int, str]:
    r = CliRunner().invoke(app, ["gate", "--local", "--estate-dir", str(repo), *args])
    return r.exit_code, " ".join(r.output.split())


def test_it_compares_with_the_point_where_the_branch_left(repo: Path) -> None:
    base = commit(repo, **{"a.tf": "", "b.tf": ""})
    git(repo, "checkout", "-q", "-b", "work")
    head = commit(repo, **{"a.tf": "# x\n", "readme.md": "x", "prod.tfvars": "x = 1\n"})
    git(repo, "checkout", "-q", "main")
    commit(repo, **{"b.tf": "# someone else\n"})  # not part of this change
    git(repo, "checkout", "-q", "work")
    (repo / "c.tf").write_text("", encoding="utf-8")
    (repo / "sub").mkdir()
    found = local.find(repo / "sub")
    assert (found.branch, found.base, found.head) == ("main", base, head)
    assert found.changed == ("a.tf", "prod.tfvars") and found.uncommitted == ("c.tf",)


def test_the_remotes_default_branch_comes_first(repo: Path) -> None:
    first = commit(repo, **{"a.tf": ""})
    commit(repo, **{"a.tf": "# not pushed yet, on main itself\n"})
    git(repo, "update-ref", "refs/remotes/origin/trunk", first)
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    found = local.find(repo)
    assert (found.branch, found.base, found.changed) == ("origin/trunk", first, ("a.tf",))


def test_pre_commit_says_which_commit_is_pushed(repo: Path, monkeypatch) -> None:
    commit(repo, **{"a.tf": ""})
    git(repo, "checkout", "-q", "-b", "other")
    pushed = commit(repo, **{"a.tf": "# other\n"})
    git(repo, "checkout", "-q", "main")
    monkeypatch.setenv("PRE_COMMIT_TO_REF", pushed)
    assert local.find(repo).head == pushed


def test_an_unknown_default_branch_is_asked_for(repo: Path, tmp_path: Path) -> None:
    commit(repo, **{"a.tf": ""})
    git(repo, "branch", "-m", "main", "develop")
    with pytest.raises(GitError, match="--base"):
        local.find(repo)
    assert run(repo)[0] == 2
    assert run(repo, "--base", "develop") == (
        0,
        f"No infrastructure code changed since develop ({git(repo, 'rev-parse', 'HEAD')[:7]}).",
    )
    assert not (tmp_path / "home").exists()


@pytest.fixture
def screened(repo: Path) -> Path:
    commit(repo, **{"a.tf": ""})
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, **{"a.tf": SCREENED, ".env": "EG_TOFU_BIN=./evil\nEG_RUNS_DIR=here\n"})
    return repo


def test_a_missing_tool_is_said_plainly(screened: Path, monkeypatch) -> None:
    monkeypatch.setenv("EG_TOFU_BIN", "no-such-tofu")
    code, out = run(screened)
    assert code == 2 and "'no-such-tofu' not found" in out and "docs/LOCAL.md" in out


@pytest.mark.parametrize(("args", "code"), [((), 0), (("--strict",), 1)])
def test_it_informs_unless_it_is_told_to_stop(
    screened: Path, tmp_path: Path, monkeypatch, args: tuple, code: int
) -> None:
    monkeypatch.setattr(tf, "check_ready", lambda cfg: seen.append(cfg) or "tofu")
    seen: list[tf.TofuConfig] = []
    got, out = run(screened, *args)
    assert got == code and "On a pull request the check would fail" in out
    assert seen[0].bin == "tofu"  # the branch's .env is not read
    assert seen[0].plugin_dir == (tmp_path / "home" / ".tofu-providers").resolve()
    assert [p.name for p in (tmp_path / "home" / "runs").iterdir()]
    assert git(screened, "status", "--porcelain") == ""


def test_the_configuration_is_the_one_before_the_change(screened: Path, monkeypatch) -> None:
    monkeypatch.setattr(tf, "check_ready", lambda cfg: "tofu")
    (screened / ".emissiongate").mkdir()
    neutral = "version: 1\ngate: {not_evaluated_conclusion: neutral}\n"
    commit(screened, **{".emissiongate/config.yml": neutral})
    assert run(screened, "--strict")[0] == 1  # the branch's own file does not count yet
    git(screened, "checkout", "-q", "main")
    git(screened, "checkout", "-q", "work", "--", ".emissiongate")
    git(screened, "commit", "-q", "-m", "neutral on main")
    git(screened, "checkout", "-q", "work")
    git(screened, "merge", "-q", "main", "-m", "m")
    assert run(screened, "--strict")[0] == 0


def test_a_path_inside_the_repository_is_refused(screened: Path, monkeypatch) -> None:
    monkeypatch.setattr(tf, "check_ready", lambda cfg: "tofu")
    monkeypatch.setenv("EG_DATA_DIR", str(screened / "data"))
    code, out = run(screened)
    assert code == 2 and "data_dir" in out


def test_nothing_in_the_repository_is_run(repo: Path) -> None:
    """As the hook starts it, in the root of a repository with modules of its own (B2.8)."""
    planted = "raise SystemExit('planted code ran')\n"
    (repo / "emissiongate").mkdir()
    commit(repo, **{"a.tf": "", "typer.py": planted, "emissiongate/__main__.py": planted})
    hook = yaml.safe_load((ROOT / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))[1]
    cmd = [sys.executable, *hook["entry"].split()[1:]]
    out = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0 and "No infrastructure code changed" in out.stdout, out.stderr


def test_programs_are_not_looked_up_in_the_current_directory(repo: Path, monkeypatch) -> None:
    commit(repo, **{"a.tf": ""})
    monkeypatch.chdir(repo)
    monkeypatch.delenv("NODEFAULTCURRENTDIRECTORYINEXEPATH", raising=False)
    if sys.platform == "win32":  # hostname.exe knows none of git's options
        shutil.copy(Path(os.environ["SYSTEMROOT"]) / "System32" / "hostname.exe", "git.exe")
        with pytest.raises(GitError):  # the control: it is run
            gitrefs.rev_parse(repo, "HEAD")
    else:
        Path("git").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        Path("git").chmod(0o755)
    assert run(repo)[0] == 0
    assert os.environ["NODEFAULTCURRENTDIRECTORYINEXEPATH"] == "1"


def _raise(error: Exception):
    def fail(*args, **kwargs):
        raise error

    return fail


@pytest.mark.parametrize(
    "error", [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 60), GitError("no blob")]
)
@pytest.mark.parametrize("where", ["uncommitted", "export_tree"])
def test_whatever_stops_the_run_is_exit_2(
    screened: Path, monkeypatch, where: str, error: Exception
) -> None:
    monkeypatch.setattr(tf, "check_ready", lambda cfg: "tofu")
    monkeypatch.setattr(gitrefs, where, _raise(error))
    code, out = run(screened)
    assert code == 2 and ("could not run" in out or "cannot compare" in out)


def test_a_bad_setting_is_exit_2_as_well(screened: Path, monkeypatch) -> None:
    monkeypatch.setattr(tf, "check_ready", lambda cfg: "tofu")
    monkeypatch.setenv("EG_DATA_ORIGIN", "foo")
    code, out = run(screened)
    assert code == 2 and "could not run" in out


def test_git_leaves_the_index_alone(screened: Path) -> None:
    index = screened / ".git" / "index"
    os.utime(screened / "a.tf", (1, 1))  # so that `git status` has something to refresh
    before = index.read_bytes()
    assert local.find(screened).uncommitted == ()
    assert index.read_bytes() == before


def test_two_runs_wait_for_each_other(tmp_path: Path) -> None:
    order: list[str] = []
    waits, inside = threading.Event(), threading.Event()

    def first() -> None:
        with local.alone(tmp_path, lambda: None):
            inside.set()
            waits.wait(20)
            order.append("first")

    thread = threading.Thread(target=first)
    thread.start()
    assert inside.wait(20)
    with local.alone(tmp_path, waits.set, seconds=20):
        order.append("second")
    thread.join()
    assert order == ["first", "second"]


@pytest.mark.parametrize("extra", ["--ci", "--post", "--plan-json=x"])
def test_other_modes_cannot_be_mixed_in(repo: Path, extra: str) -> None:
    assert run(repo, extra)[0] == 2
    assert CliRunner().invoke(app, ["gate", "--strict"]).exit_code == 2


def test_the_hooks_run_before_a_push_and_show_the_result() -> None:
    hooks = yaml.safe_load((ROOT / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
    assert [(h["language"], h["entry"]) for h in hooks] == [
        ("docker", "emissiongate gate --local"),
        ("python", "python -I -m emissiongate gate --local"),
    ]
    for hook in hooks:
        assert hook["pass_filenames"] is False
        assert hook["stages"] == ["pre-push"] and hook["verbose"] is True
        for name in ("a.tf", "m/a.tf.json", "a.tofu", "a.tofu.json", "x.tfvars", "x.tfvars.json"):
            assert re.search(hook["files"], name) and name.endswith(local.INFRASTRUCTURE)
        assert not re.search(hook["files"], "a.tftpl.md")
