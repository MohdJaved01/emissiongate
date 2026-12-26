"""The evidence of a run: any edit is found, a result can be made again, and a copy has no names
(ADR-0052 to 0054, THREAT_MODEL B7). No tofu, no network."""

from __future__ import annotations

import dataclasses
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import plandocs as d
import pytest
import respx
from test_publish import HEAD, REASON, REPO, Api
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import load_settings
from emissiongate.core.factors import Factors
from emissiongate.core.ledger import Ledger
from emissiongate.orchestrator import evidence, pseudonyms
from emissiongate.orchestrator.gate import Gate, PlanFiles
from emissiongate.orchestrator.publish import Publisher
from emissiongate.tools.scm.github import GitHub

BASE_SHA = "b" * 40
KEY = "a key for tests only, made up here"
SECRET = "hunter2-secret"
OWNER = "Olga Owner"
CONFIG = f"""version: 1
gate:
  rules:
    - name: production
      environments: [prod]
      approval: {{approvers: {{users: [alice, carol]}}}}
  break_glass: {{users: [dave]}}
suppressions:
  - {{resource_id: aws_autoscaling_group.old, intervention: graviton, owner: {OWNER},
     reason: Waiting for Xavier, until: 2026-01-01}}
"""


def _plan() -> dict:
    """One resource for every way a figure is made: measured, a mix of types, a volume, assumed,
    and one that has no figure."""
    volume = {"size": 500, "type": "gp3", "availability_zone": "eu-west-1a"}
    where = {"region": "eu-west-1"}
    nodes = {
        "instance_types": ["m5.large", "m5a.large"],
        "scaling_config": [{"desired_size": 3, "max_size": 4, "min_size": 1}],
        "capacity_type": "ON_DEMAND",
        "arn": d.arn("eks", "eu-west-1", "nodegroup/c/g/1"),
    }
    return d.plan(
        [
            d.change("aws_autoscaling_group.web", "update", d.asg(6), d.asg(60)),
            d.change("aws_launch_template.t", "no-op", d.template(), d.template()),
            d.change("aws_ebs_volume.v", "create", None, volume | where),
            d.change("aws_eks_node_group.g", "create", None, nodes | where),
            d.change("aws_instance.a", "create", None, {"instance_type": "m5.large"} | where),
            d.change("aws_instance.b", "create", None, {"instance_type": "zz9.large"} | where),
        ],
        configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
        variables={"db_password": {"value": SECRET}},
    )


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """(the evaluate run, the publish run) of a pull request that alice accepted."""
    data = tmp_path / "telemetry"
    (data / "metrics").mkdir(parents=True)
    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=600)
    series = {"synthetic": False, "start": start.isoformat()}
    series |= {"running": [6] * 600, "cpu": [0.2] * 600}
    (data / "metrics" / "web.json").write_text(json.dumps(series), encoding="utf-8")
    prices = {"schema_version": 1, "source": "billing", "as_of": "2026-12-01"}
    hours = {"eu-west-1": {"m5.2xlarge": 0.4, "m5.large": 0.1, "c5.metal": 77.7}}
    stored = {"eu-west-1": {"gp3": 0.08}}
    prices |= {"instance_usd_per_hour": hours, "storage_usd_per_gb_month": stored}
    (data / "prices.json").write_text(json.dumps(prices), encoding="utf-8")
    (tmp_path / "org").mkdir()
    (tmp_path / "org" / "config.yml").write_text(CONFIG, encoding="utf-8")
    monkeypatch.setenv("EG_DATA_ORIGIN", "customer")
    monkeypatch.setenv("EG_IMAGE", "example.invalid/gate@sha256:" + "0" * 64)
    s = dataclasses.replace(
        load_settings(tmp_path, ci=True),
        runs_dir=tmp_path / "evaluated",
        data_dir=data,
        org_config=tmp_path / "org",
    )
    (tmp_path / "estate" / ".git").mkdir(parents=True)
    plan = tmp_path / "plan.json"
    plan.write_bytes(d.raw(_plan()))
    one = Gate(s, tmp_path / "estate", BASE_SHA, HEAD, pr=7, repo=REPO, plans=PlanFiles(plan)).run()
    with respx.mock:
        Api().accepted_by_alice()
        s = dataclasses.replace(s, runs_dir=tmp_path / "published")
        scm = GitHub("test-token-not-real", REPO)
        two = Publisher(s, tmp_path / "evaluated", REPO, HEAD, scm, "main").run()
    assert (one.result.status, two.status) == ("ack_required", "accepted")
    assert {p.quantified for p in one.result.projections} == {True, False}
    assert len(one.result.projections) == 5
    return one.run_dir, two.run_dir


def _replay(run: Path) -> evidence.Replayed:
    return evidence.replay_run(run, Factors.load())


def _cli(*args: object, **env: str):
    return CliRunner().invoke(app, [str(a) for a in args], env=env)


def test_a_run_is_whole_and_its_result_can_be_made_again(runs) -> None:
    for run in runs:
        found = evidence.check(run)
        assert found.problems == () and found.evidence.engine.image
        again = _replay(run)
        assert (again.differences, again.notes) == ([], [])
        shown = _cli("gate", "--replay", run)
        assert shown.exit_code == 0 and "Reproduced exactly" in shown.output
        assert _cli("evidence", "verify", run).exit_code == 0
        assert _cli("ledger", "verify", run).exit_code == 0
    one, two = (evidence.read(r) for r in runs)
    assert (one.status, two.status) == ("ack_required", "accepted")
    read = {x.read_by for x in one.inputs}
    assert read == {"config.read_organisation", "prices.load", "metrics.load", "plan.read"}
    assert (runs[1] / "evaluation" / "evidence.json").read_bytes() == (
        runs[0] / "evidence.json"
    ).read_bytes()


def test_the_record_has_no_secret_and_no_price_that_was_not_used(runs) -> None:
    for run in runs:
        for f in (x for x in run.rglob("*") if x.is_file()):
            data = f.read_bytes()
            assert SECRET.encode() not in data and b"test-token" not in data, f
            assert b"c5.metal" not in data and b"77.7" not in data, f


def _rewrite(path: Path, *pairs: tuple[str, str]) -> None:
    text = path.read_text(encoding="utf-8")
    for old, new in pairs:
        assert old in text
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (lambda r: _rewrite(r / "gate_result.json", ("alice", "mallory")), "gate_result.json was"),
        (lambda r: (r / "comment.md").unlink(), "comment.md is missing"),
        (lambda r: (r / "more.json").write_text("{}"), "'more.json' was added"),
        (lambda r: next((r / "evaluation" / "blobs").iterdir()).write_text("{}"), "was changed"),
        (lambda r: _rewrite(r / "evaluation" / "inputs.json", ("m5.large", "m6i.large")), "inputs"),
        (lambda r: _rewrite(r / "evidence.json", ('"accepted"', '"pass"')), None),
    ],
    ids=["result", "gone", "added", "payload", "evaluation", "the list itself"],
)
def test_any_edit_of_a_run_is_found(runs, edit, why: str | None) -> None:
    before = evidence.check(runs[1]).sha256
    edit(runs[1])
    found = evidence.check(runs[1])
    if why is None:  # only the signature, or a kept hash, can say so
        assert found.sha256 != before
        return
    assert any(why in p for p in found.problems)
    shown = _cli("evidence", "verify", runs[1])
    assert shown.exit_code == 1 and "not as it was written" in shown.output


def _edit_ledger(run: Path, statement: str) -> None:
    conn = sqlite3.connect(run / "ledger.sqlite")
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("DROP TRIGGER events_no_delete")
    conn.execute(statement)
    conn.commit()
    conn.close()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE events SET detail = replace(detail, 'alice', 'mallory')",
        "DELETE FROM events WHERE seq = (SELECT max(seq) FROM events)",
    ],
)
def test_ledger_verify_finds_an_edit(runs, statement: str) -> None:
    _edit_ledger(runs[1], statement)
    shown = _cli("ledger", "verify", runs[1])
    assert shown.exit_code == 1 and "not as it was written" in shown.output
    assert _cli("evidence", "verify", runs[1]).exit_code == 1


def _sealed_again(run: Path) -> None:
    """Someone who can write the files can also write a list that fits them."""
    old = evidence.read(run)
    new = old.model_copy(update={"files": evidence.files(run)})
    evidence.write(run / "evidence.json", new)


@pytest.mark.parametrize(
    ("file", "old", "new", "why"),
    [
        ("inputs.json", '"count": 60', '"count": 6', "the figure of aws_autoscaling_group.web"),
        ("inputs.json", '"gp3": 0.08', '"gp3": 0.09', "the figure of aws_ebs_volume.v"),
        ("inputs.json", '"cpu": 0.2', '"cpu": 0.3', "the figure of aws_autoscaling_group.web"),
        ("evaluation.json", '"status": "ack_required"', '"status": "pass"', "the status"),
    ],
)
def test_a_replay_finds_what_does_not_follow(runs, file: str, old: str, new: str, why: str) -> None:
    _rewrite(runs[0] / file, (old, new))
    _sealed_again(runs[0])
    assert evidence.check(runs[0]).problems == ()
    assert why in _replay(runs[0]).differences
    assert _cli("gate", "--replay", runs[0]).exit_code == 1


def test_a_replay_finds_an_acceptance_that_nobody_gave(runs) -> None:
    for name in ("gate_result.json", "comment.md"):
        _rewrite(runs[1] / name, ("alice", "mallory"))
    _sealed_again(runs[1])
    assert _replay(runs[1]).differences == ["the ledger has no such acceptance"]


def test_a_replay_uses_the_policy_of_the_run(runs) -> None:
    _rewrite(runs[1] / "inputs.json", ('"ack_kg_co2e_yr": 100', '"ack_kg_co2e_yr": 1000000'))
    _sealed_again(runs[1])
    assert "it was accepted, and nothing asked for that" in _replay(runs[1]).differences


def test_another_version_is_named_and_not_guessed(runs) -> None:
    sha = evidence.read(runs[0]).engine.factors_sha256
    _rewrite(runs[0] / "inputs.json", (str(sha), "0" * 64))
    shown = _cli("gate", "--replay", runs[0])
    assert shown.exit_code == 2 and "replay it with example.invalid/gate@sha256:" in shown.output


@pytest.mark.parametrize("args", [("--pr", "7"), ("--ci",), ("--local",), ("--head", "x")])
def test_a_replay_goes_alone(tmp_path: Path, args: tuple[str, ...]) -> None:
    shown = _cli("gate", "--replay", tmp_path, *args)
    assert shown.exit_code == 2 and "goes alone" in shown.output


def test_a_directory_without_evidence_is_no_pass(tmp_path: Path) -> None:
    for args in (("evidence", "verify"), ("ledger", "verify"), ("gate", "--replay")):
        assert _cli(*args, tmp_path).exit_code == 2
    (tmp_path / "evidence.json").write_text('{"schema_version": 2}', encoding="utf-8")
    assert _cli("evidence", "verify", tmp_path).exit_code == 2


@pytest.mark.parametrize("path", ["../secret", "/etc/passwd", "a/../../b", "C:\\x", "a//b"])
def test_a_listed_path_never_leaves_the_directory(runs, path: str) -> None:
    old = evidence.read(runs[0])
    more = old.files[0].model_copy(update={"path": path})
    evidence.write(runs[0] / "evidence.json", old.model_copy(update={"files": [*old.files, more]}))
    (problem,) = evidence.check(runs[0]).problems
    assert "is not a name this program writes" in problem


def test_a_refused_configuration_leaves_evidence_too(tmp_path: Path) -> None:
    (tmp_path / "org").mkdir()
    (tmp_path / "org" / "config.yml").write_text("version: 1\nmystery: 1\n", encoding="utf-8")
    s = dataclasses.replace(
        load_settings(tmp_path, ci=True), runs_dir=tmp_path / "runs", org_config=tmp_path / "org"
    )
    (tmp_path / "e").mkdir()
    with respx.mock:
        Api()
        scm = GitHub("test-token-not-real", REPO)
        run = Publisher(s, tmp_path / "e", REPO, HEAD, scm, "main").run()
    found = evidence.check(run.run_dir)
    assert found.problems == () and found.evidence.status == "refused"
    assert _cli("gate", "--replay", run.run_dir).exit_code == 2


# ---- export ----


def test_export_gives_a_line_for_the_run_and_for_each_event(runs, tmp_path: Path) -> None:
    out = tmp_path / "out.jsonl"
    assert _cli("evidence", "export", *runs, "--out", out).exit_code == 0
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    one, two = (r for r in rows if r["type"] == "emissiongate.run")
    assert (one["status"], two["status"]) == ("ack_required", "accepted")
    assert (two["accepted_by"], two["accepted_how"]) == ("alice", "approval")
    events = [r for r in rows if r["type"] == "emissiongate.event"]
    assert len(events) == one["ledger_events"] + two["ledger_events"]
    assert all(e["repo"] == REPO and e["pr_number"] == 7 and len(e["hash"]) == 64 for e in events)


# ---- a copy without names ----


def test_a_copy_has_no_names_and_can_still_be_checked(runs, tmp_path: Path) -> None:
    out = tmp_path / "copy"
    shown = _cli("evidence", "pseudonymise", runs[1], "--out", out, EG_PSEUDONYM_KEY=KEY)
    assert shown.exit_code == 0, shown.output
    names = ("alice", "carol", "dave", OWNER, REASON, "Xavier", KEY)
    for f in (x for x in out.rglob("*") if x.is_file()):
        text = f.read_bytes().decode("utf-8", errors="replace").casefold()
        assert not [n for n in names if n.casefold() in text], f
    found = evidence.check(out)
    assert found.problems == ()
    assert found.evidence.pseudonymised_from == evidence.check(runs[1]).sha256
    again = _replay(out)
    assert (again.status, again.differences) == ("accepted", [])
    assert again.notes == ["there is no comment to compare"]
    result = json.loads((out / "gate_result.json").read_text(encoding="utf-8"))
    policy = json.loads((out / "inputs.json").read_text(encoding="utf-8"))["policy"]
    rules = {r["name"]: r for r in policy["gate"]["rules"]}
    assert result["accepted_by"] in rules["production"]["approval"]["approvers"]["users"]


def test_the_same_person_has_the_same_pseudonym_with_one_key_only(runs, tmp_path: Path) -> None:
    who = []
    for i, key in enumerate((KEY, KEY, KEY + "!")):
        pseudonyms.pseudonymise(runs[1], tmp_path / f"c{i}", key)
        doc = json.loads((tmp_path / f"c{i}" / "gate_result.json").read_text(encoding="utf-8"))
        who.append(doc["accepted_by"])
    assert who[0] == who[1] != who[2]


def test_a_copy_is_not_made_of_what_was_changed_or_with_a_short_key(runs, tmp_path: Path) -> None:
    out = tmp_path / "copy"
    with pytest.raises(evidence.EvidenceError, match="32 characters"):
        pseudonyms.pseudonymise(runs[1], out, "short")
    (runs[1] / "comment.md").unlink()
    with pytest.raises(evidence.EvidenceError, match="not as it was written"):
        pseudonyms.pseudonymise(runs[1], out, KEY)
    assert not out.exists()


def test_a_name_in_an_unexpected_place_stops_the_copy(runs, tmp_path: Path) -> None:
    ledger = Ledger(runs[1] / "ledger.sqlite", evidence.read(runs[1]).run_id, datetime.now)
    ledger.append(state="X", kind="decision", detail={"new_key": "alice"})
    ledger.close()
    old = evidence.read(runs[1])
    more = {"ledger_head": ledger.head, "ledger_events": old.ledger_events + 1}
    evidence.write(
        runs[1] / "evidence.json",
        old.model_copy(update={"files": evidence.files(runs[1]), **more}),
    )
    with pytest.raises(evidence.EvidenceError, match=r"a name is still in ledger\.sqlite"):
        pseudonyms.pseudonymise(runs[1], tmp_path / "copy", KEY)
    assert not (tmp_path / "copy").exists()


def test_an_existing_directory_is_never_touched(runs, tmp_path: Path) -> None:
    out = tmp_path / "copy"
    out.mkdir()
    (out / "mine.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(evidence.EvidenceError, match="exists already"):
        pseudonyms.pseudonymise(runs[1], out, KEY)
    assert (out / "mine.txt").read_text(encoding="utf-8") == "keep"
    shutil.rmtree(out)
