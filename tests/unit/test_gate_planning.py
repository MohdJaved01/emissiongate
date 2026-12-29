"""How the gate uses OpenTofu: several plans at the same time, and only the suggestions that would
be shown (ADR-0062). A stand-in plans the one shape these tests write, so no tofu runs."""

from __future__ import annotations

import dataclasses
import re
import subprocess
import threading
import time
from pathlib import Path

import plandocs as d
import pytest

from emissiongate.config import load_settings
from emissiongate.contracts import PlanResult
from emissiongate.core.ledger import Ledger
from emissiongate.orchestrator import gate as module
from emissiongate.orchestrator.gate import Gate, GateRun
from emissiongate.tools import tf

GROUP = """resource "aws_launch_template" "t{n}" {{
  image_id      = var.ami_x86_64
  instance_type = "{itype}"
}}

resource "aws_autoscaling_group" "g{n}" {{
  desired_capacity   = {size}
  availability_zones = ["eu-west-1a"]
  launch_template {{
    id = aws_launch_template.t{n}.id
  }}
}}
"""
ROOT = 'provider "aws" {\n  region = "eu-west-1"\n}\nvariable "ami_x86_64" {}\n'
TYPES = ["m5.large", "m5.4xlarge", "m5.xlarge", "m5.2xlarge", "c5.4xlarge", "r5.4xlarge"]


class Tofu:
    """In place of `tf.Workspace`."""

    planning, together, checked, bad, slow = 0, 0, [], frozenset(), 0.0
    lock = threading.Lock()

    def __init__(self, cfg, where: Path, folder="", select=None, var_files=()) -> None:
        self.cfg, self.dir = cfg, where / folder
        self.home, self.history = where, []

    def __enter__(self) -> Tofu:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def add_file(self, name: str, text: str) -> None:
        pass

    def _plan(self, files: dict[str, str]) -> dict:
        texts = {f.name: f.read_text(encoding="utf-8") for f in sorted(self.dir.glob("g*.tf"))}
        resources, configs = [], []
        for text in (texts | files).values():
            n, itype, size = re.search(
                r'"t(\d+)".*?instance_type\s*= "(.+?)".*?desired_capacity\s*= (\d+)', text, re.S
            ).groups()
            group, template = f"aws_autoscaling_group.g{n}", f"aws_launch_template.t{n}"
            sizes = dict.fromkeys(("desired_capacity", "min_size", "max_size"), int(size))
            tags = [
                {"key": k, "value": v, "propagate_at_launch": True}
                for k, v in (("Environment", "prod"), ("Owner", "web"))
            ]
            more = {"availability_zones": ["eu-west-1a"], "launch_template": [{}], "tag": tags}
            resources += [
                d.resource(group, sizes | more | {"mixed_instances_policy": []}),
                d.resource(
                    template,
                    {"instance_type": itype, "tags": None, "tag_specifications": None},
                ),
            ]
            block = {"id": d.refs(f"{template}.id", template)}
            configs += [d.config(group, {"launch_template": [block]}), d.config(template)]
        return d.plan(resources=resources, configs=configs)

    def _ran(self, *args: str, code: int = 0) -> None:
        self.history.append(tf.CommandResult(list(args), code, "", "", 1))

    def plan_json(self) -> tuple[PlanResult, dict]:
        with Tofu.lock:
            Tofu.planning += 1
            Tofu.together = max(Tofu.together, Tofu.planning)
        time.sleep(Tofu.slow)
        self._ran("plan")
        with Tofu.lock:
            Tofu.planning -= 1
        return self._result(True), self._plan({})

    def check_json(self, files: dict[str, str]) -> tuple[PlanResult, dict | None]:
        (name,) = files
        Tofu.checked.append(name)
        ok = name not in Tofu.bad
        self._ran("plan", code=0 if ok else 1)
        return self._result(ok), self._plan(files) if ok else None

    @staticmethod
    def _result(ok: bool) -> PlanResult:
        return PlanResult(
            ok=ok, command="plan", exit_code=0 if ok else 1, stderr_tail="", attempt=1
        )


@pytest.fixture
def tofu(monkeypatch: pytest.MonkeyPatch) -> type[Tofu]:
    Tofu.planning, Tofu.together, Tofu.checked, Tofu.bad, Tofu.slow = 0, 0, [], frozenset(), 0.0
    monkeypatch.setattr(module.tf, "Workspace", Tofu)
    return Tofu


def _repo(tmp: Path, folders: list[str], config: str = "") -> Path:
    repo = tmp / "estate"

    def git(*args: str) -> None:
        name = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")
        subprocess.run(["git", *name, *args], cwd=repo, check=True, capture_output=True)

    repo.mkdir()
    git("init", "-q", "-b", "main")
    for size, branch in ((2, "main"), (8, "change")):
        for folder in folders:
            here = repo / folder
            here.mkdir(exist_ok=True)
            (here / "main.tf").write_text(ROOT, encoding="utf-8", newline="\n")
            for n, itype in enumerate(TYPES):
                text = GROUP.format(n=n, itype=itype, size=size)
                (here / f"g{n}.tf").write_text(text, encoding="utf-8", newline="\n")
        if config:
            (repo / ".emissiongate").mkdir(exist_ok=True)
            (repo / ".emissiongate" / "config.yml").write_text(config, encoding="utf-8")
        if branch != "main":
            git("checkout", "-q", "-b", branch)
        git("add", "-A")
        git("commit", "-q", "-m", branch)
    return repo


def _run(tmp: Path, repo: Path, runs: str = "runs") -> GateRun:
    settings = dataclasses.replace(load_settings(tmp, ci=True), runs_dir=tmp / runs)
    return Gate(settings, repo, "main", "change", config_from_base=True).run()


def test_only_the_suggestions_that_are_shown_are_planned(tmp_path: Path, tofu) -> None:
    run = _run(tmp_path, _repo(tmp_path, [""]))
    shown = run.result.suggestions
    assert len(shown) == 3 == len(tofu.checked), (run.comment, tofu.checked)
    deltas = [g.kg_co2e_yr_delta_vs_head for g in shown]
    assert deltas == sorted(deltas) and deltas[-1] < 0


def _git(repo: Path, *args: str) -> None:
    who = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")
    subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True)


def _another(repo: Path, branch: str, size: int) -> None:
    """A commit on `branch` that sets the size of a group which the pull request leaves alone."""
    _git(repo, "checkout", "-q", branch)
    text = GROUP.format(n=9, itype=TYPES[0], size=size)
    (repo / "g9.tf").write_text(text, encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"{size} on {branch}")


def _with_another(tmp_path: Path) -> Path:
    repo = _repo(tmp_path, [""])
    _another(repo, "main", 20)
    _git(repo, "checkout", "-q", "change")
    _git(repo, "merge", "-q", "--no-edit", "main")
    return repo


@pytest.mark.parametrize("size", [100, 0], ids=["others added", "others removed"])
def test_what_others_merged_is_no_part_of_the_change(tmp_path: Path, tofu, size: int) -> None:
    """Up to 0.7.0 the last commit was compared with the target as it is now. Then an increase that
    others had merged since hid the pull request's own, and a check that should ask passed."""
    repo = _with_another(tmp_path)
    before = _run(tmp_path, repo).result
    assert before.status == "ack_required"
    _another(repo, "main", size)
    after = _run(tmp_path, repo, "again").result
    assert after.status == before.status and after.head_sha == before.head_sha
    assert after.net_kg_co2e_yr == before.net_kg_co2e_yr > 0


def test_a_decrease_that_the_target_has_does_not_hide_an_increase(tmp_path: Path, tofu) -> None:
    """The branch copies a decrease that others have merged since it began."""
    repo = _with_another(tmp_path)
    alone = _run(tmp_path, repo).result
    _another(repo, "main", 0)
    _another(repo, "change", 0)
    result = _run(tmp_path, repo, "again").result
    assert result.status == alone.status == "ack_required"
    assert result.net_kg_co2e_yr == alone.net_kg_co2e_yr > 0


def test_one_that_does_not_plan_makes_room_for_the_next(tmp_path: Path, tofu) -> None:
    repo = _repo(tmp_path, [""])
    best = _run(tmp_path, repo).result.suggestions[0]
    first, tofu.checked = tofu.checked[0], []
    tofu.bad = frozenset({first})
    run = _run(tmp_path, repo, "again")
    shown = run.result.suggestions
    assert len(shown) == 3 and best.address not in {g.address for g in shown}
    assert first in tofu.checked and len(tofu.checked) > 3
    events = Ledger(run.run_dir / "ledger.sqlite", run.run_dir.name, lambda: None).events()
    dropped = [e.detail for e in events if e.kind == "fallback" and e.agent == "validator"]
    assert {x["address"] for x in dropped} == {best.address}


def test_the_number_of_tries_has_an_end(tmp_path: Path, tofu, monkeypatch) -> None:
    tofu.bad = frozenset(f"g{n}.tf" for n in range(len(TYPES)))
    monkeypatch.setattr(module, "MAX_CHECKS", 4)
    run = _run(tmp_path, _repo(tmp_path, [""]))
    assert run.result.suggestions == [] and len(tofu.checked) == 4
    assert "suggestions stopped after 4 were tried" in run.comment
    assert run.result.status == "ack_required"  # the figure does not depend on them


def test_projects_are_planned_together_and_recorded_in_order(
    tmp_path: Path, tofu, monkeypatch
) -> None:
    folders = ["a", "b", "c", "d", "e"]
    listed = "version: 1\nprojects:\n" + "".join(f"  - {{dir: {f}}}\n" for f in folders)
    repo = _repo(tmp_path, folders, listed)
    tofu.slow = 0.05
    found = {}
    for workers in (1, 4):
        tofu.together = 0
        monkeypatch.setattr(module, "WORKERS", workers)
        monkeypatch.setattr(module.os, "cpu_count", lambda: 8)
        run = _run(tmp_path, repo, f"runs{workers}")
        assert tofu.together == workers
        r = run.result
        assert [p.name for p in r.projects] == folders and len(r.suggestions) == 3
        events = Ledger(run.run_dir / "ledger.sqlite", run.run_dir.name, lambda: None).events()
        plans = [e.detail for e in events if e.tool == "tofu.plan" and "side" in e.detail]
        assert [(x["project"], x["side"]) for x in plans] == [
            (f, side) for f in folders for side in ("base", "head")
        ]
        own = {"ledger_run_id": "", "projection_event_id": None}
        bare = [g.model_copy(update={"ledger_event_id": 0}) for g in r.suggestions]
        found[workers] = r.model_copy(update=own | {"suggestions": bare}).model_dump()
        for p in found[workers]["projections"]:
            p.pop("ledger_event_id", None)
    assert found[1] == found[4]


def test_a_suggestion_that_cannot_be_tried_does_not_cost_the_result(tmp_path, tofu) -> None:
    """GATE §5: the check is unaffected, also if OpenTofu itself fails."""
    check = tofu.check_json

    def fails_once(self, files):
        self._ran("init", code=1)
        tofu.checked.append("")
        if len(tofu.checked) == 1:
            raise tf.TofuError("tofu init failed: no space left")
        return check(self, files)

    tofu.check_json = fails_once
    try:
        run = _run(tmp_path, _repo(tmp_path, [""]))
    finally:
        tofu.check_json = check
    assert run.result.status == "ack_required" and len(run.result.suggestions) == 3
    events = Ledger(run.run_dir / "ledger.sqlite", run.run_dir.name, lambda: None).events()
    dropped = [e for e in events if e.kind == "fallback" and e.agent == "validator"]
    assert len(dropped) == 1 and sum(e.tool == "tofu.init" for e in events) == 4


@pytest.mark.parametrize(
    ("error", "stops"), [(OSError("cannot fork"), False), (KeyError("x"), True)]
)
def test_all_that_ran_is_recorded_whatever_one_plan_does(
    tmp_path: Path, tofu, monkeypatch, error: Exception, stops: bool
) -> None:
    folders = ["a", "b"]
    listed = "version: 1\nprojects:\n" + "".join(f"  - {{dir: {f}}}\n" for f in folders)
    repo = _repo(tmp_path, folders, listed)
    monkeypatch.setattr(module.os, "cpu_count", lambda: 8)
    plan = tofu.plan_json

    def fails_for_a(self):
        self._ran("init")
        if self.dir.name == "a":
            raise error
        return plan(self)

    monkeypatch.setattr(tofu, "plan_json", fails_for_a)
    if stops:
        with pytest.raises(KeyError):
            _run(tmp_path, repo)
    else:
        r = _run(tmp_path, repo).result
        assert [p.reason_code for p in r.projects] == ["plan_failed", None]
    (file,) = (tmp_path / "runs").glob("*/ledger.sqlite")
    events = Ledger(file, file.parent.name, lambda: None).events()
    assert sum(e.tool == "tofu.init" for e in events) == 4
    assert sum(e.tool == "tofu.plan" and "side" in e.detail for e in events) == 2
