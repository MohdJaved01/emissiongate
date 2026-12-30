"""The evidence of a run: any edit is found, a result can be made again, and a copy has no names
(ADR-0052 to 0054, THREAT_MODEL B7). No tofu, no network."""

from __future__ import annotations

import dataclasses
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import plandocs as d
import pytest
import respx
from test_publish import BASE, HEAD, REASON, REPO, Api
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import load_settings
from emissiongate.contracts import RunInputs
from emissiongate.core import ledger as ledgers
from emissiongate.core.factors import Factors
from emissiongate.core.ledger import Ledger
from emissiongate.core.methodology import METHODOLOGY_VERSION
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


class Setup:
    """A pull request, its evaluation, and what the platform says when it is published."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, config: str = CONFIG) -> None:
        self.tmp = tmp
        self.settings = _settings(tmp, monkeypatch, config)
        self.plan = tmp / "plan.json"
        self.plan.write_bytes(d.raw(_plan()))

    def evaluate(self, **kw):
        plans = PlanFiles(self.plan)
        return Gate(
            self.settings, self.tmp / "estate", BASE_SHA, HEAD, pr=7, repo=REPO, plans=plans, **kw
        ).run()

    def publish(self, path: Path | None = None):
        s = dataclasses.replace(self.settings, runs_dir=self.tmp / "published")
        scm = GitHub("test-token-not-real", REPO)
        return Publisher(s, path or self.tmp / "evaluated", REPO, HEAD, scm, "main").run()


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """(the evaluate run, the publish run) of a pull request that alice accepted."""
    setup = Setup(tmp_path, monkeypatch)
    one = setup.evaluate()
    with respx.mock:
        Api().accepted_by_alice()
        two = setup.publish()
    assert (one.result.status, two.status) == ("ack_required", "accepted")
    assert {p.quantified for p in one.result.projections} == {True, False}
    assert len(one.result.projections) == 5
    return one.run_dir, two.run_dir


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str):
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
    (tmp_path / "org" / "config.yml").write_text(config, encoding="utf-8")
    monkeypatch.setenv("EG_DATA_ORIGIN", "customer")
    monkeypatch.setenv("EG_IMAGE", "example.invalid/gate@sha256:" + "0" * 64)
    (tmp_path / "estate" / ".git").mkdir(parents=True)
    return dataclasses.replace(
        load_settings(tmp_path, ci=True),
        runs_dir=tmp_path / "evaluated",
        data_dir=data,
        org_config=tmp_path / "org",
    )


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


def _in_virginia(setup: Setup) -> None:
    setup.plan.write_bytes(setup.plan.read_bytes().replace(b"eu-west-1", b"us-east-1"))


@respx.mock
def test_an_evaluation_from_before_an_update_is_published_and_replayed_by_its_own_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The evaluate job ran with methodology 1.2, which had no second grid value in the US, and the
    publish job with this version (ADR-0074). Each run is made again by its own rules."""
    setup = Setup(tmp_path, monkeypatch)
    _in_virginia(setup)
    with monkeypatch.context() as before:
        older = Factors.load().without_us_grid()
        before.setattr(Factors, "load", lambda *_: older)
        for module in ("gate", "evidence"):
            before.setattr(f"emissiongate.orchestrator.{module}.METHODOLOGY_VERSION", "1.2")
        one = setup.evaluate()
    assert one.result.methodology_version == "1.2"
    Api().accepted_by_alice()
    two = setup.publish()
    assert two.status == "accepted"
    for run in (one.run_dir, two.run_dir):
        assert _replay(run).differences == []
        assert "EPA" not in (run / "comment.md").read_text(encoding="utf-8")
    assert evidence.read(two.run_dir).engine.methodology_version == METHODOLOGY_VERSION
    _refuses_a_version_it_was_not_made_with(one.run_dir, two.run_dir)
    # A run that says it is older and has the newer factors is not taken for either.
    record = one.run_dir / "inputs.json"
    doc = json.loads(record.read_text(encoding="utf-8"))
    doc["factors_sha256"] = Factors.load().sha256
    with pytest.raises(evidence.EvidenceError, match="other factors or rules"):
        evidence._factors_of(RunInputs.model_validate(doc), Factors.load(), "version x")


def _refuses_a_version_it_was_not_made_with(one: Path, two: Path) -> None:
    """The version decides the range, so every record of a run must name the same one."""

    def relabel(file: Path, *path: str, **changed: str) -> bytes:
        kept = file.read_bytes()
        doc = json.loads(kept)
        at = doc
        for key in path:
            at = at[key]
        at |= changed
        file.write_text(json.dumps(doc), encoding="utf-8")
        return kept

    newer = {"methodology_version": METHODOLOGY_VERSION}
    # 1. The result says it was made by the newer rules, in every place where it says so.
    for run in (one, two):
        of = run if run == one else run / "evaluation"
        files = {of / "evaluation.json": ("result",), of / "gate_result.json": ()}
        files |= {run / "gate_result.json": ()}
        kept = {f: relabel(f, *path, **newer) for f, path in files.items()}
        comment = run / "comment.md"
        kept[comment] = comment.read_bytes()
        said = kept[comment].replace(
            b"Methodology 1.2", f"Methodology {METHODOLOGY_VERSION}".encode()
        )
        assert said != kept[comment]
        comment.write_bytes(said)
        assert any("methodology" in x for x in _replay(run).differences), run
        for f, data in kept.items():
            f.write_bytes(data)
    # 2. The record of the engine and that of the facts name different rules.
    newer |= {"factors_sha256": Factors.load().sha256}
    for run, record in ((one, one), (two, two / "evaluation")):
        kept_one = relabel(record / "evidence.json", "engine", **newer)
        with pytest.raises(evidence.EvidenceError, match="name different versions"):
            _replay(run)
        (record / "evidence.json").write_bytes(kept_one)
        assert _replay(run).differences == []


def test_a_run_in_the_us_has_epas_values_and_is_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = Setup(tmp_path, monkeypatch)
    _in_virginia(setup)
    run = setup.evaluate()
    assert "from EPA eGRID 2023" in (run.run_dir / "comment.md").read_text(encoding="utf-8")
    assert _replay(run.run_dir).differences == []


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


NOT_SAID = "who accepted it, or why nobody did, is not what the ledger says"
NOT_THE_POLICY = "the policy does not judge an acceptance as the ledger says"


@pytest.mark.parametrize(
    "stricter",
    [
        {"approvers": {"users": ["zed"]}},
        {"approvers": {"teams": ["leads"]}},
        {"min_reason_chars": 400},
        {"ticket": "OPS-#"},
        {"separation_of_duties": True},
    ],
    ids=["people", "team", "length", "ticket", "author"],
)
def test_a_replay_asks_the_policy_again_about_who_accepted(runs, stricter: dict) -> None:
    path = runs[1] / "inputs.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["policy"]["gate"]["approval"] = stricter
    path.write_text(json.dumps(doc), encoding="utf-8", newline="\n")
    _sealed_again(runs[1])
    assert NOT_THE_POLICY in _replay(runs[1]).differences


def test_a_run_that_evaluates_and_publishes_is_replayed_like_two(tmp_path, monkeypatch) -> None:
    """`gate --post`: its result is not the evaluation's, because someone accepted it."""
    with respx.mock:
        Api().accepted_by_alice()
        run = Setup(tmp_path, monkeypatch).evaluate(scm=GitHub("test-token-not-real", REPO))
    assert run.result.status == "accepted" and _replay(run.run_dir).differences == []
    kept = {n: (run.run_dir / n).read_bytes() for n in ("gate_result.json", "comment.md")}
    for name in kept:
        _rewrite(run.run_dir / name, ("alice", "mallory"))
    assert _replay(run.run_dir).differences == [NOT_SAID]
    (run.run_dir / "gate_result.json").write_bytes(kept["gate_result.json"])
    (run.run_dir / "comment.md").unlink()
    doc = json.loads(kept["gate_result.json"])
    doc["projections"] = doc["projections"][:1]
    (run.run_dir / "gate_result.json").write_text(json.dumps(doc), encoding="utf-8")
    assert _replay(run.run_dir).differences == ["the result is not the one that was evaluated"]


def test_an_evaluation_whose_record_was_changed_is_all_that_is_kept(tmp_path, monkeypatch) -> None:
    """What the pull request's side writes never decides whether publish's own record is whole."""
    setup = Setup(tmp_path, monkeypatch)
    before = setup.evaluate().run_dir
    good = (before / "evidence.json").read_bytes()
    for i, bad in enumerate((b"{}", good.replace(b'"schema_version": 1', b'"schema_version": 2'))):
        (before / "evidence.json").write_bytes(bad)
        with respx.mock:
            Api()
            setup.settings = dataclasses.replace(setup.settings)
            run = setup.publish().run_dir
        assert evidence.check(run).problems == ()
        assert [f.name for f in (run / "evaluation").iterdir()] == ["evaluation.json"]
        with pytest.raises(evidence.EvidenceError, match="left no usable record"):
            _replay(run)
        pseudonyms.pseudonymise(run, tmp_path / f"copy{i}", KEY)
        assert (tmp_path / f"copy{i}" / "evaluation" / "evaluation.json").is_file()
        shutil.rmtree(run)


def _inner(before: Path, **changes: object) -> None:
    """The evaluate side seals whatever it likes."""
    old = evidence.read(before)
    new = {"files": evidence.files(before), **changes}
    evidence.write(before / "evidence.json", old.model_copy(update=new))


def _note(run: Path, note: str) -> None:
    doc = json.loads((run / "evaluation.json").read_text(encoding="utf-8"))
    (run / "evaluation.json").write_text(json.dumps(doc | {"notes": [note]}), encoding="utf-8")
    _inner(run)


def _with(run: Path, name: str, text: str) -> None:
    (run / name).write_text(text, encoding="utf-8")
    _inner(run)


def _grow(run: Path) -> None:
    """A small file whose rows are large when they are read."""
    (run / "ledger.sqlite").unlink()
    big = "detail TEXT GENERATED ALWAYS AS (hex(zeroblob(1000))) VIRTUAL"
    names = [c for c in ledgers.COLUMNS.split(", ") if c != "detail"]
    conn = sqlite3.connect(run / "ledger.sqlite")
    conn.execute(f"CREATE TABLE events ({', '.join(names)}, {big}, previous, hash)")
    conn.execute("INSERT INTO events (seq, run_id) VALUES (1, 'x')")
    conn.commit()
    conn.close()
    with pytest.raises(ledgers.LedgerReadError, match="does not write"):
        ledgers.verify(run / "ledger.sqlite")
    _inner(run)


HOSTILE = {
    "another kind": lambda r: _inner(r, kind="sweep"),
    "a copy": lambda r: _inner(r, pseudonymised_from="0" * 64),
    "no json": lambda r: _with(r, "prediction.json", "not json"),
    "no result": lambda r: _with(r, "gate_result.json", "{}"),
    "a note": lambda r: _note(r, "thanks dave"),
    "a name like a word": lambda r: _note(r, "x (owner: accepted)"),
    "a ledger that grows": _grow,
}


@pytest.mark.parametrize("what", HOSTILE)
def test_the_evaluate_side_never_stops_the_copy_of_what_published(
    tmp_path, monkeypatch, what: str
) -> None:
    setup = Setup(tmp_path, monkeypatch)
    HOSTILE[what](setup.evaluate().run_dir)
    with respx.mock:
        Api()
        run = setup.publish().run_dir
    assert evidence.check(run).problems == ()
    made = pseudonyms.pseudonymise(run, tmp_path / "copy", KEY)
    assert evidence.check(tmp_path / "copy").problems == ()
    files = [f for f in (tmp_path / "copy").rglob("*") if f.is_file()]
    assert not [f for f in files if b"dave" in f.read_bytes()]
    if what == "a note":
        assert made.without_evaluation and not (tmp_path / "copy" / "evaluation").exists()
        assert _cli("gate", "--replay", tmp_path / "copy").exit_code == 2


def test_a_large_value_is_not_read_into_memory(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.sqlite", "r", lambda: datetime.now(UTC))
    ledger.append(state="S", kind="decision", detail={"x": "y" * (ledgers.MAX_VALUE + 1)})
    ledger.close()
    with pytest.raises(ledgers.LedgerReadError, match="cannot be read"):
        ledgers.verify(tmp_path / "ledger.sqlite")


def test_what_nothing_was_measured_of_is_replayed_too(tmp_path, monkeypatch) -> None:
    """With thresholds of zero, and no figure at all."""
    config = "version: 1\ngate: {ack_kg_co2e_yr: 0, warn_kg_co2e_yr: 0}\n"
    setup = Setup(tmp_path, monkeypatch, config)
    values = {"instance_type": "zz9.large", "region": "eu-west-1"}
    setup.plan.write_bytes(d.raw(d.plan([d.change("aws_instance.a", "create", None, values)])))
    one = setup.evaluate()
    assert one.result.status == "not_evaluated" and _replay(one.run_dir).differences == []


def test_what_lies_beside_an_evaluation_is_not_kept(tmp_path, monkeypatch) -> None:
    setup = Setup(tmp_path, monkeypatch)
    before = setup.evaluate().run_dir
    (before / "plan.json").write_text(SECRET, encoding="utf-8")
    (before / "blobs" / "notes.txt").write_text(SECRET, encoding="utf-8")
    with respx.mock:
        Api()
        run = setup.publish(before / "evaluation.json").run_dir
    assert evidence.check(run).problems == () and _replay(run).differences == []
    assert not [f for f in run.rglob("*") if f.is_file() and SECRET.encode() in f.read_bytes()]


def test_a_replay_works_where_a_region_is_not_known(tmp_path, monkeypatch) -> None:
    """The demo's prices are for any region, but a figure needs one."""
    setup = Setup(tmp_path, monkeypatch)
    table = {"synthetic": True, "instance_usd_per_hour_synthetic": {"m5.large": 0.1}}
    (tmp_path / "telemetry" / "prices.json").unlink()
    path = tmp_path / "telemetry" / "prices_synthetic.json"
    path.write_text(json.dumps(table), encoding="utf-8")
    setup.plan.write_bytes(
        d.raw(d.plan([d.change("aws_instance.a", "create", None, {"instance_type": "m5.large"})]))
    )
    run = setup.evaluate().run_dir
    assert _replay(run).differences == []


def test_a_replay_finds_an_acceptance_that_nobody_gave(runs) -> None:
    for name in ("gate_result.json", "comment.md"):
        _rewrite(runs[1] / name, ("alice", "mallory"))
    _sealed_again(runs[1])
    assert _replay(runs[1]).differences == [NOT_SAID]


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


def test_a_link_is_never_followed(runs, tmp_path: Path) -> None:
    blobs = runs[0] / "blobs"
    blobs.rename(tmp_path / "elsewhere")
    try:
        blobs.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    except OSError:  # Windows lets few accounts make one; CI does
        _winapi = pytest.importorskip("_winapi")
        _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(blobs))
    found = evidence.check(runs[0]).problems
    assert any("is a link, or behind one" in p for p in found) and "'blobs' was added" in found
    assert _cli("evidence", "verify", runs[0]).exit_code == 1


def test_a_file_that_cannot_be_opened_is_not_called_changed(runs, monkeypatch) -> None:
    """Exit 1 says that somebody edited the run. A path too long for Windows says no such thing."""

    def refuse(path: Path) -> str:
        raise FileNotFoundError(2, "The system cannot find the path specified")

    monkeypatch.setattr(evidence, "sha256", refuse)
    for args in (("evidence", "verify"), ("gate", "--replay")):
        shown = _cli(*args, runs[0])
        assert shown.exit_code == 2 and "cannot be read" in shown.output


def test_a_path_too_long_for_windows_says_what_to_do(tmp_path: Path) -> None:
    gone = FileNotFoundError(2, "The system cannot find the path specified")
    deep = tmp_path / ("x" * evidence.WINDOWS_MAX_PATH)
    assert "a folder with a shorter path" in evidence._unreadable(deep, "a.json", gone, True)
    assert "shorter path" not in evidence._unreadable(deep, "a.json", gone, False)
    assert "shorter path" not in evidence._unreadable(Path("a.json"), "a.json", gone, True)


def test_damage_is_reported_and_never_a_crash(runs, tmp_path: Path) -> None:
    _edit_ledger(runs[0], "UPDATE events SET state = x'00ff' WHERE seq = 2")
    for command in ("ledger", "evidence"):
        shown = _cli(command, "verify", runs[0])
        assert shown.exit_code == 1 and "event 2 was changed" in shown.output
    _edit_ledger(runs[1], "UPDATE events SET detail = 'no json' WHERE seq = 2")
    assert _cli("evidence", "export", runs[1]).exit_code == 2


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
    assert again.notes == [
        "the reasons are not in this copy, so they were not judged again",
        "there is no comment to compare",
    ]
    result = json.loads((out / "gate_result.json").read_text(encoding="utf-8"))
    policy = json.loads((out / "inputs.json").read_text(encoding="utf-8"))["policy"]
    rules = {r["name"]: r for r in policy["gate"]["rules"]}
    assert result["accepted_by"] in rules["production"]["approval"]["approvers"]["users"]


APPROVERS = """version: 1
gate:
  approval: {approvers: {users: [Carol, erin]}, ticket: "OPS-#"}
suppressions:
  - {resource_id: aws_autoscaling_group.old, intervention: graviton, owner: leads,
     reason: Waiting for Xavier, until: 2099-01-01}
"""


def _copied(run: Path, out: Path) -> str:
    """All the text of a copy, which must be whole and give the same result."""
    pseudonyms.pseudonymise(run, out, KEY)
    assert evidence.check(out).problems == () and _replay(out).differences == []
    files = [f for f in out.rglob("*") if f.is_file()]
    return "".join(f.read_bytes().decode("utf-8", errors="replace") for f in files).casefold()


def test_a_copy_does_not_name_those_who_could_have_accepted(tmp_path, monkeypatch) -> None:
    setup = Setup(tmp_path, monkeypatch, APPROVERS)
    setup.evaluate()
    with respx.mock:
        Api().accepted_by_alice()
        run = setup.publish()
    said = json.loads((run.run_dir / "gate_result.json").read_text(encoding="utf-8"))
    assert "only the user `Carol` or the user `erin` can accept it" in said["not_accepted"]
    text = _copied(run.run_dir, tmp_path / "copy")
    assert not [n for n in ("alice", "carol", "erin", "xavier") if n in text]
    assert "only the user `person-" in text and "a ticket like `ops-#`" in text


def test_a_copy_has_no_login_from_an_error_of_the_platform(tmp_path, monkeypatch) -> None:
    """The address that failed has the login in it, of someone the run never named."""
    monkeypatch.setattr("time.sleep", lambda _: None)
    setup = Setup(tmp_path, monkeypatch)
    setup.evaluate()
    with respx.mock:
        Api().accepted_by_alice()
        url = f"{BASE}/collaborators/alice/permission"
        respx.get(url).mock(return_value=httpx.Response(500))
        run = setup.publish()
    assert run.status == "ack_required" and _replay(run.run_dir).differences == []
    text = _copied(run.run_dir, tmp_path / "copy")
    assert "alice" not in text and "http 500" in text


def test_a_team_may_own_a_suppression(tmp_path, monkeypatch) -> None:
    """The same word is then a person's place in one field and a team in another."""
    config = APPROVERS.replace("users: [Carol, erin]", "teams: [leads]")
    setup = Setup(tmp_path, monkeypatch, config)
    setup.evaluate()
    with respx.mock:
        Api()
        run = setup.publish()
    assert '"leads"' in _copied(run.run_dir, tmp_path / "copy")


@pytest.mark.parametrize("owner", ["web", "telemetry", "gate", "prod"])
def test_an_owner_may_be_called_like_a_resource_or_a_folder(tmp_path, monkeypatch, owner) -> None:
    setup = Setup(tmp_path, monkeypatch, APPROVERS.replace("owner: leads", f"owner: {owner}"))
    setup.evaluate()
    with respx.mock:
        Api()
        run = setup.publish()
    _copied(run.run_dir, tmp_path / "copy")


def test_two_rules_may_write_a_name_differently(tmp_path, monkeypatch) -> None:
    config = """version: 1
gate:
  approval: {approvers: {users: [Carol]}}
  rules:
    - {name: all, paths: ["."], approval: {approvers: {users: [carol]}}}
"""
    setup = Setup(tmp_path, monkeypatch, config)
    setup.evaluate()
    with respx.mock:
        Api().accepted_by_alice()
        run = setup.publish()
    said = json.loads((run.run_dir / "gate_result.json").read_text(encoding="utf-8"))
    assert said["not_accepted"] == ["only the user `Carol` can accept it"]
    _copied(run.run_dir, tmp_path / "copy")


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
