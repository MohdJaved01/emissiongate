"""`emissiongate deliver` in a terminal and in GitHub Actions, without a network."""

from __future__ import annotations

from pathlib import Path

import deliveries as d
import pytest
from typer.testing import CliRunner, Result

from emissiongate.cli import app
from emissiongate.contracts import CodeRef
from emissiongate.orchestrator import deliver
from emissiongate.tools import scm
from emissiongate.tools.scm import Approval


@pytest.fixture
def ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, d.Host]:
    """The directory of a run, and the host that the command will talk to."""
    s, repo = d.settings(tmp_path), tmp_path / "repo"
    sha = d.commit(repo, {"envs/web.tf": d.OLD, ".emissiongate/config.yml": d.ALLOWED})
    folder = d.sweep(s, CodeRef(commit=sha, directory="envs"), [d.draft()])
    host = d.Host(repo)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scm, "connect_fixes", lambda name: host)
    init = deliver.Deliverer.__init__

    def with_clock(self: deliver.Deliverer, *args: object, **kw: object) -> None:
        init(self, *args, clock=lambda: d.NOW, **kw)  # type: ignore[arg-type, misc]

    monkeypatch.setattr(deliver.Deliverer, "__init__", with_clock)
    for name in ("CI", "GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(name, raising=False)
    return folder, host


def _call(folder: Path, *more: str, answer: str = "") -> Result:
    args = ["deliver", str(folder), "--repo", d.REPO, "--checkout", "repo", *more]
    return CliRunner().invoke(app, args, input=answer)


def test_a_person_is_asked_in_a_terminal(ready: tuple[Path, d.Host]) -> None:
    folder, host = ready
    said = _call(folder, answer="n\n")
    assert said.exit_code == 1 and host.calls == []
    assert "Rightsize web" in said.output and "not approved" in said.output
    assert _call(folder, answer="y\n").exit_code == 0 and len(host.pulls) == 1


def test_the_option_answers_the_question(ready: tuple[Path, d.Host]) -> None:
    folder, host = ready
    assert _call(folder, "--approve").exit_code == 0 and len(host.pulls) == 1


def test_in_actions_the_option_approves_nothing(
    ready: tuple[Path, d.Host], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, host = ready
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "12")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    said = _call(folder, "--approve", "--environment", "sweep")
    assert said.exit_code == 1 and "nobody approved" in said.output and host.calls == []
    host.approved = [Approval("ann", ("sweep",))]
    assert _call(folder, "--environment", "sweep").exit_code == 0
    assert "approved by `ann`" in host.pulls[0].body


@pytest.mark.parametrize("attempt", ["2", ""])
def test_the_approval_of_a_run_is_not_used_again(
    ready: tuple[Path, d.Host], monkeypatch: pytest.MonkeyPatch, attempt: str
) -> None:
    """GitHub keeps the approvals when somebody starts the same run again."""
    folder, host = ready
    host.approved = [Approval("ann", ("sweep",))]
    for name, value in {"ACTIONS": "true", "RUN_ID": "12", "RUN_ATTEMPT": attempt}.items():
        monkeypatch.setenv(f"GITHUB_{name}", value)
    said = _call(folder, "--environment", "sweep")
    assert said.exit_code == 1 and host.calls == []
    assert "start a new one" in " ".join(said.output.split())


def test_another_ci_has_no_person_who_approves(
    ready: tuple[Path, d.Host], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, host = ready
    monkeypatch.setenv("CI", "true")
    said = _call(folder, "--approve")
    assert said.exit_code == 1 and host.calls == []
    assert "person in a terminal" in " ".join(said.output.split())


def test_the_repository_must_be_named(ready: tuple[Path, d.Host]) -> None:
    said = CliRunner().invoke(app, ["deliver", str(ready[0])])
    assert said.exit_code == 2 and "--repo" in said.output
