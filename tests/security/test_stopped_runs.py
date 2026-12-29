"""`run --resume` takes what a stopped run had finished, if nothing has changed (B9.13)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import plandocs as d
import pytest
from sweeprepo import HOURS, commit, metrics_file
from typer.testing import CliRunner

from emissiongate.agents import validator
from emissiongate.cli import app
from emissiongate.config import load_settings
from emissiongate.contracts import PlanResult
from emissiongate.core.ledger import Ledger
from emissiongate.llm.client import Tier
from emissiongate.llm.factory import LLM
from emissiongate.orchestrator import evidence, resume
from emissiongate.orchestrator import machine as machines
from emissiongate.orchestrator.budget import BudgetExceeded
from emissiongate.orchestrator.machine import Machine, SweepResult
from emissiongate.orchestrator.measure import Measurement

NAMES = ("api", "web")
START = datetime(2026, 10, 5, tzinfo=UTC)


class Case:
    """A customer's repository with two groups that can be smaller, and no OpenTofu."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        repo, data = tmp_path / "code", tmp_path / "data"
        repo.mkdir()
        data.mkdir()
        self.repo, self.planned, self.stop_after = repo, [], 1
        code = [self._code(n) for n in NAMES]
        (repo / "main.tf").write_text("".join(code), encoding="utf-8")
        commit(repo, "main.tf")
        changes, configs = [], []
        for n in NAMES:
            metrics_file(data, n, running=[6] * HOURS)
            group = d.asg() | {"name": n}
            group["tag"] = [
                {"key": k, "value": v, "propagate_at_launch": True}
                for k, v in (("Owner", "data"), ("Environment", "prod"))
            ]
            group["launch_template"] = [{"id": f"lt-{n}", "name": "", "version": "3"}]
            template = d.template(id=f"lt-{n}", tags={}, tags_all={}, tag_specifications=[])
            address = f"aws_launch_template.{n}"
            changes += [
                d.change(f"aws_autoscaling_group.{n}", "no-op", group, group),
                d.change(address, "no-op", template, template),
            ]
            configs += [d.config(f"aws_autoscaling_group.{n}"), d.config(address)]
        self.plan = tmp_path / "plan.json"
        self.plan.write_bytes(d.raw(d.plan(changes, configs=configs)))
        monkeypatch.setenv("EG_DATA_ORIGIN", "customer")
        self.settings = replace(
            load_settings(tmp_path), data_dir=data, estate_dir=repo, runs_dir=tmp_path / "runs"
        )
        monkeypatch.setattr(Machine, "_workspace", lambda *_: object())
        monkeypatch.setattr(validator, "validate", self._validate)
        self.now = START

    @staticmethod
    def _code(n: str) -> str:
        return (
            f'resource "aws_launch_template" "{n}" {{\n  instance_type = "m5.2xlarge"\n}}\n'
            f'resource "aws_autoscaling_group" "{n}" {{\n  launch_template {{\n'
            f"    id = aws_launch_template.{n}.id\n  }}\n}}\n"
        )

    def _validate(self, ctx, ws, facts, cand, decision, *_):  # type: ignore[no-untyped-def]
        if len(self.planned) == self.stop_after:
            raise BudgetExceeded("max_wall_seconds", 1, 1)
        self.planned.append(cand.resource_id)
        ok = PlanResult(ok=True, command="tofu plan", exit_code=0, attempt=1)
        files = {"main.tf": f"# {cand.resource_id}\n"}
        base = {"main.tf": "0" * 40}
        return validator.Validation(
            cand, decision, [ok], files, base, [cand.resource_id], "-a\n+b\n", ok=True
        )

    def run(self, earlier: resume.Earlier | None = None, llm: LLM | None = None) -> SweepResult:
        self.now += timedelta(minutes=1)
        clock = lambda: self.now  # noqa: E731
        machine = Machine(
            self.settings, "offline", 42, "p", clock=clock, plan=self.plan, earlier=earlier, llm=llm
        )
        return machine.run()

    def read(self, run: SweepResult) -> resume.Earlier:
        return resume.read(self.settings.runs_dir, run.manifest.run_id)


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Case:
    return Case(tmp_path, monkeypatch)


def test_only_the_rest_is_done_again(case: Case) -> None:
    first = case.run()
    assert first.manifest.final_state == "BUDGET_STOPPED" and len(first.drafts) == 1
    case.stop_after = 9
    second = case.run(case.read(first))
    assert second.manifest.final_state == "DONE" and len(second.drafts) == 2
    assert sorted(case.planned) == ["api", "web"]  # each of them once
    assert second.drafts[0].files == first.drafts[0].files
    assert f"1 of 1 finished fixes are from {first.manifest.run_id}" in second.manifest.notes
    events = Ledger(second.run_dir / "ledger.sqlite", "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    (taken,) = [e for e in events if e.tool == "candidate.taken"]
    assert taken.detail["from_run"] == first.manifest.run_id
    body = second.drafts[0].body_md
    assert f"validated `#{taken.seq}`" in body and second.manifest.run_id in body
    assert first.manifest.run_id not in body
    assert not evidence.check(second.run_dir).problems


def test_a_run_that_was_killed_can_be_resumed(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """It left no manifest and no evidence, only its ledger."""

    def killed(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(Machine, "_manifest", killed)
        case.run()
    (run_id,) = [p.name for p in case.settings.runs_dir.iterdir()]
    assert len(resume.read(case.settings.runs_dir, run_id).finished) == 1


@pytest.mark.parametrize("what", ["code", "policy", "mode", "load", "tools", "suppression"])
def test_nothing_is_taken_if_the_work_would_be_another(
    case: Case, what: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = case.run()
    case.stop_after, before = 9, len(case.planned)
    if what == "code":
        (case.repo / "more.tf").write_text("# more\n", encoding="utf-8")
        commit(case.repo, "more.tf")
    elif what == "policy":
        (case.repo / ".emissiongate").mkdir()
        text = "version: 1\nschedule_allowed_environments: [dev]\n"
        (case.repo / ".emissiongate" / "config.yml").write_text(text, encoding="utf-8")
        commit(case.repo, ".emissiongate/config.yml")
    elif what == "tools":
        monkeypatch.setattr(machines.tf, "identity", lambda *_: "another OpenTofu")
    elif what == "suppression":
        (case.repo / ".emissiongate").mkdir()
        text = (
            "version: 1\nsuppressions:\n  - {resource_id: x, intervention: rightsize, owner: o, "
            "reason: synthetic, until: 2027-01-01}\n"
        )
        (case.repo / ".emissiongate" / "config.yml").write_text(text, encoding="utf-8")
        commit(case.repo, ".emissiongate/config.yml")
    elif what == "load":
        for n in NAMES:
            metrics_file(case.settings.data_dir, n, running=[6] * HOURS, cpu=[0.11] * HOURS)
    earlier = case.read(first)
    if what == "mode":
        seq, done = next(iter(earlier.finished.values()))
        earlier = replace(earlier, finished={"0" * 64: (seq, done)})
    second = case.run(earlier)
    assert len(second.drafts) == 2 and len(case.planned) == before + 2
    assert any(n.startswith("0 of 1") for n in second.manifest.notes)


def test_a_run_that_is_not_as_it_was_or_finished_is_refused(case: Case) -> None:
    first = case.run()
    runs = case.settings.runs_dir
    for name in ("no-such-run", "../code", ".."):
        with pytest.raises(resume.ResumeError, match="there is no run"):
            resume.read(runs, name)
    case.stop_after = 9
    with pytest.raises(resume.ResumeError, match="it finished"):
        case.read(case.run())
    blob = next(
        p
        for p in (first.run_dir / "blobs").iterdir()
        if "files" in json.loads(p.read_text(encoding="utf-8"))
    )
    blob.write_text(blob.read_text(encoding="utf-8").replace("# ", "#  "), encoding="utf-8")
    with pytest.raises(resume.ResumeError, match="not as it was written"):
        case.read(first)
    ran = CliRunner().invoke(app, ["run", "--resume", "no-such-run", "--approve"])
    assert ran.exit_code == 1


class Meter:
    error = None

    def __init__(self, *_: object) -> None: ...

    def start(self) -> None: ...

    def stop(self) -> Measurement:
        return Measurement(0.001, 0.001, 0, 0, 0.0007, 1.0, "x", "estimated", "t", 700.0, "g")


def test_a_run_that_took_fixes_has_no_payback(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """The energy that the earlier run used is not in the figure."""
    monkeypatch.setattr(machines, "Tracker", Meter)
    first = case.run()
    assert first.manifest.sci is not None and first.manifest.sci.payback_ratio_proposed
    case.stop_after = 9
    sci = case.run(case.read(first)).manifest.sci
    assert sci is not None and sci.missing == ["earlier_run"]
    assert sci.payback_ratio_proposed is None


def test_the_repository_can_forbid_the_model(case: Case) -> None:
    """Its policy is only read after the start, when whoever runs it has allowed the model."""

    class Never:
        def chat(self, *_: object) -> dict:
            raise AssertionError("it was asked")

    (case.repo / ".emissiongate").mkdir()
    text = json.dumps(case.settings.policy() | {"llm": {"providers": [], "hosts": []}})
    (case.repo / ".emissiongate" / "policy.yaml").write_text(text, encoding="utf-8")
    commit(case.repo, ".emissiongate/policy.yaml")
    case.stop_after, tier = 9, Tier("m", "low")
    run = case.run(llm=LLM(Never(), tier, tier, "ollama", False))
    assert len(run.drafts) == 2 and run.manifest.llm["calls"] == 0
    assert any("by the repository's policy" in n for n in run.manifest.notes)


@pytest.mark.parametrize("elsewhere", [True, False])
def test_the_report_says_if_the_model_ran_elsewhere(
    case: Case, monkeypatch: pytest.MonkeyPatch, elsewhere: bool
) -> None:
    """Its energy is then in no figure, and a payback would look better than it is."""

    class Down:
        def chat(self, *_: object) -> dict:
            raise ConnectionError("down")

    monkeypatch.setattr(machines, "Tracker", Meter)
    case.stop_after = 9
    tier = Tier("m", "low")
    provider = "openai_compat" if elsewhere else "ollama"
    run = case.run(llm=LLM(Down(), tier, tier, provider, elsewhere))
    report = (run.run_dir / "report.html").read_text(encoding="utf-8")
    assert run.manifest.sci is not None and len(run.drafts) == 2
    assert ("Inference energy not measured" in report) is elsewhere
    assert (run.manifest.sci.payback_ratio_proposed is None) is elsewhere
