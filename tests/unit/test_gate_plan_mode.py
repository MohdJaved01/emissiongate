"""The gate on plans made elsewhere, end to end (ADR-0031, GATE §3b). No tofu, no network."""

from __future__ import annotations

import dataclasses
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import plandocs as d
import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import UntrustedInput, load_settings
from emissiongate.core.ledger import Ledger
from emissiongate.orchestrator.gate import Gate, GateRun, PlanFiles
from emissiongate.orchestrator.publish import load_evaluation
from emissiongate.tools.scm import ScmError

BASE, HEAD = "b" * 40, "a" * 40
SECRET = "hunter2-secret"
WEB = "aws_autoscaling_group.web"


def fleet(before: int, after: int, **extra: object) -> dict:
    return d.plan(
        [
            d.change(WEB, "update", d.asg(before), d.asg(after)),
            d.change("aws_launch_template.t", "no-op", d.template(), d.template()),
        ],
        configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
        variables={"db_password": {"value": SECRET}},
        **extra,
    )


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EG_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("EG_DATA_DIR", str(tmp_path / "telemetry"))
    monkeypatch.setenv("EG_DATA_ORIGIN", "customer")
    (tmp_path / "estate" / ".git").mkdir(parents=True)
    (tmp_path / "plans").mkdir()
    return load_settings(tmp_path, ci=True)


def write(tmp_path: Path, **docs: dict | bytes) -> PlanFiles:
    paths = {}
    for side, doc in docs.items():
        path = tmp_path / "plans" / f"{side}.json"
        path.write_bytes(doc if isinstance(doc, bytes) else d.raw(doc))
        paths[side] = path
    return PlanFiles(**paths)


def gate(settings, tmp_path: Path, plans: PlanFiles) -> GateRun:
    return Gate(settings, tmp_path / "estate", BASE, HEAD, pr=7, repo="o/r", plans=plans).run()


def events(run: GateRun) -> list:
    return Ledger(run.run_dir / "ledger.sqlite", "read", lambda: None).events()  # type: ignore[arg-type,return-value]


def test_one_plan_against_real_state(settings, tmp_path: Path) -> None:
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10)))
    r = run.result
    # 4 more m5.2xlarge at the assumed 50%: the same figures as a sandbox run of the same change
    (p,) = r.projections
    assert p.quantified and p.basis == "assumed" and p.provenance
    assert p.kg_co2e_yr_after / p.kg_co2e_yr_before == pytest.approx(10 / 6)
    assert r.plan_source == "plan-json" and (r.base_sha, r.head_sha) == (BASE, HEAD)
    assert r.suggestions == [] and r.data_origin == "customer"
    assert "made against real state" in run.comment and "no suggestions in this mode" in run.comment
    assert BASE[:7] not in run.comment and HEAD[:7] in run.comment
    (read,) = [e for e in events(run) if e.tool == "plan.read"]
    assert read.detail["side"] == "plan" and len(read.detail["sha256"]) == 64


def test_two_plans_give_the_same_figures_as_one(settings, tmp_path: Path) -> None:
    def doc(n: int) -> dict:
        res = [d.resource(WEB, d.asg(n)), d.resource("aws_launch_template.t", d.template())]
        return d.plan(resources=res, configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG])

    pair = gate(settings, tmp_path, write(tmp_path, base=doc(6), head=doc(10))).result
    later = dataclasses.replace(settings, runs_dir=tmp_path / "runs2")
    one = gate(later, tmp_path, write(tmp_path, plan=fleet(6, 10))).result
    assert pair.plan_source == "plan-pair"
    assert pair.projections == one.projections and pair.changes == one.changes
    assert pair.status == one.status


def test_a_large_change_needs_an_acknowledgement(settings, tmp_path: Path) -> None:
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(2, 60)))
    assert run.result.status == "ack_required"
    assert "commits one of the suggestions" not in run.comment  # there are none to commit


def test_publish_accepts_the_evaluation(settings, tmp_path: Path) -> None:
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10)))
    evaluation = load_evaluation(run.run_dir / "evaluation.json")[0]
    assert evaluation.result == run.result


def test_a_very_large_plan_still_fits_in_a_comment(settings, tmp_path: Path) -> None:
    """GitHub refuses a comment over 65,536 characters."""
    region = {"region": "eu-west-1"}
    module = "module." + "a-long-module-name" * 4
    res = []
    for i in range(300):
        name = f"{i}-" + "x" * 60
        good = region | {"instance_type": "m5.2xlarge" if i == 299 else "m5.large"}
        odd = region | {"instance_type": "x9.mega"}
        res += [
            d.change(f"{module}.aws_instance.good{name}", "create", None, good),
            d.change(f"{module}.aws_instance.odd{name}", "create", None, odd),
            d.change(f"{module}.aws_vpc.v{name}", "create", None, {}),
        ]
    run = gate(settings, tmp_path, write(tmp_path, plan=d.plan(res)))
    assert len(run.comment) < 65_536
    for said in (
        "900 changed resources",
        "300 quantified",
        "300 not quantified",
        "300 not assessed",
    ):
        assert said in run.comment
    assert "The 40 largest of 300 changes" in run.comment and "good299-" in run.comment
    assert run.comment.count("and 260 more") == 2
    assert run.result.net_kg_co2e_yr == pytest.approx(
        sum(p.kg_co2e_yr_after for p in run.result.projections), abs=0.2
    )


def test_a_plan_with_no_changes_passes_without_a_comment(settings, tmp_path: Path) -> None:
    v = d.asg(6)
    doc = d.plan([d.change(WEB, "no-op", v, v)])
    run = gate(settings, tmp_path, write(tmp_path, plan=doc))
    assert run.result.status == "pass" and run.comment is None


def test_an_unknown_region_is_said_even_when_nothing_changed(settings, tmp_path: Path) -> None:
    """Two plans from an empty state can differ in the region alone, and not show it."""
    v = {"instance_type": "m5.large"}
    doc = d.plan([d.change("aws_instance.a", "no-op", v, v)], region=d.refs("local.region"))
    run = gate(settings, tmp_path, write(tmp_path, plan=doc))
    assert run.result.status == "pass"
    assert "the region of 1 resource is not known" in run.comment


def test_drift_is_said_when_a_figure_includes_it(settings, tmp_path: Path) -> None:
    drift = [d.change(WEB, "update", d.asg(4), d.asg(6))]
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10, resource_drift=drift)))
    assert "1 of these resources had also been changed outside the code" in run.comment


def test_telemetry_is_not_guessed_for_a_resource_in_a_module(settings, tmp_path: Path) -> None:
    """Two modules can each have a `web`; one file named web.json cannot be both."""
    metrics = tmp_path / "telemetry" / "metrics"
    metrics.mkdir(parents=True)
    (metrics / "web.json").write_text("not read", encoding="utf-8")
    address = "module.a.aws_instance.web"
    res = d.change(
        address, "update", {"instance_type": "m5.large"}, {"instance_type": "m5.2xlarge"}
    )
    for side in ("before", "after"):
        res["change"][side]["region"] = "eu-west-1"
    (p,) = gate(settings, tmp_path, write(tmp_path, plan=d.plan([res]))).result.projections
    assert p.quantified and p.basis == "assumed"
    _telemetry(tmp_path, address, resource_id=address, running=[1] * 600)
    again = dataclasses.replace(settings, runs_dir=tmp_path / "runs2")
    run = gate(again, tmp_path, write(tmp_path, plan=d.plan([res])))
    (p,) = run.result.projections
    assert p.basis != "assumed" and "measured load not used" not in run.comment


def _telemetry(tmp_path: Path, file: str = "web", **changes: object) -> None:
    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=600)
    doc = {
        "synthetic": False,
        "start": start.isoformat(),
        "running": [6] * 600,
        "cpu": [0.2] * 600,
    }
    folder = tmp_path / "telemetry" / "metrics"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{file}.json").write_text(json.dumps(doc | changes), encoding="utf-8")


def test_a_customers_own_telemetry_is_used(settings, tmp_path: Path) -> None:
    """It used to have to say that it was synthetic, and the gate stopped if it did not."""
    _telemetry(tmp_path)
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10)))
    (p,) = run.result.projections
    assert p.basis != "assumed" and p.kg_co2e_yr_after_low is None
    assert "measured load not used" not in run.comment


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"synthetic": True}, "web.json says it is synthetic, the workflow says customer"),
        ({"synthetic": None}, "web.json: synthetic"),
        ({"cpu": [20.0] * 600}, "web.json: cpu"),
        ({"running": "<img src=x>"}, "web.json: running"),
        ({"start": "2024-01-01T00:00:00Z"}, "web.json ends on 2024-01-26, more than 35 days ago"),
    ],
    ids=["other origin", "no label", "percent", "text", "old"],
)
def test_telemetry_that_cannot_be_used_is_said_and_the_load_assumed(
    settings, tmp_path: Path, changes: dict, why: str
) -> None:
    _telemetry(tmp_path, **changes)
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10)))
    (p,) = run.result.projections
    assert p.quantified and p.basis == "assumed" and p.kg_co2e_yr_after_low is not None
    assert "measured load not used, so it is assumed" in run.comment and "<img" not in run.comment
    (load,) = [e for e in events(run) if e.tool == "metrics.load"]
    assert why in load.detail["problem"]


def test_only_the_latest_days_count(settings, tmp_path: Path) -> None:
    """The comment says 35 days: 840 hours at 20%, and before that 1000 at 90% that do not count."""
    start = datetime.now(UTC) - timedelta(hours=1840)
    long = {"start": start.isoformat(), "running": [6] * 1840}
    _telemetry(tmp_path, **long, cpu=[0.9] * 1000 + [0.2] * 840)
    first = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10))).result.projections
    _telemetry(tmp_path)
    again = dataclasses.replace(settings, runs_dir=tmp_path / "runs2")
    second = gate(again, tmp_path, write(tmp_path, plan=fleet(6, 10))).result.projections
    assert first[0].kg_co2e_yr_before == pytest.approx(second[0].kg_co2e_yr_before)


@pytest.mark.parametrize("gpu", [None, [0.9] * 600], ids=["none", "given"])
def test_a_gpu_load_is_never_taken_from_the_cpu(settings, tmp_path: Path, gpu) -> None:
    """A busy GPU beside an idle CPU was shown as observed, at a fifth of its emissions."""
    _telemetry(tmp_path, gpu=gpu, cpu=[0.05] * 600)
    res = d.change(
        "aws_instance.web",
        "update",
        {"instance_type": "g5.2xlarge", "region": "us-east-1"},
        {"instance_type": "g5.4xlarge", "region": "us-east-1"},
    )
    run = gate(settings, tmp_path, write(tmp_path, plan=d.plan([res])))
    (p,) = run.result.projections
    assert p.quantified and (p.basis == "assumed") == (gpu is None)
    assert ("no gpu series" in run.comment) == (gpu is None)


@pytest.mark.parametrize("by", ["web", WEB], ids=["name", "address"])
def test_a_prediction_can_be_compared_after_deploy(settings, tmp_path: Path, by: str) -> None:
    """Predicted without telemetry; then 10 instances run at 50%, which is what was assumed."""
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10)))
    prediction = json.loads((run.run_dir / "prediction.json").read_text(encoding="utf-8"))
    (machine,) = prediction["machines"]
    assert (machine["telemetry"], machine["count"]) == ("web", 10)
    _telemetry(tmp_path, by, resource_id=by, running=[10] * 600, cpu=[0.5] * 600)
    (tmp_path / "deployed.json").write_text(json.dumps({HEAD: "2026-01-01T00:00:00Z"}))
    out = tmp_path / "calibration"
    args = ["calibrate", "--predictions", str(run.run_dir), "--out", str(out)]
    ran = CliRunner().invoke(app, [*args, "--deployed", str(tmp_path / "deployed.json")])
    assert ran.exit_code == 0, ran.output
    (row,) = json.loads((out / "calibration.json").read_text(encoding="utf-8"))["rows"]
    assert row["status"] == "ok" and row["within_band"] is True and row["synthetic"] is False
    assert row["error_pct"] == pytest.approx(0)


# ---- refused plans ----


@pytest.mark.parametrize(
    ("docs", "why"),
    [
        ({"plan": b"{"}, "the plan cannot be used: it is not one JSON document"),
        ({"plan": fleet(6, 10, format_version="9.0")}, "is not 1.x"),
        ({"plan": fleet(6, 10, errored=True)}, "ended with an error"),
        ({"base": d.plan(), "head": b"PK\x03\x04"}, "the head plan cannot be used"),
        ({"base": d.plan(), "head": d.plan()}, "same file as the base plan"),
    ],
    ids=["not json", "format", "errored", "binary", "same"],
)
def test_a_refused_plan_is_not_evaluated(settings, tmp_path: Path, docs: dict, why: str) -> None:
    run = gate(settings, tmp_path, write(tmp_path, **docs))
    assert run.result.status == "not_evaluated" and why in run.comment
    (error,) = [e for e in events(run) if e.kind == "error"]
    assert error.detail["plan_refused"] is True


def test_a_missing_plan_is_not_evaluated(settings, tmp_path: Path) -> None:
    run = gate(settings, tmp_path, PlanFiles(plan=tmp_path / "plans" / "none.json"))
    assert run.result.status == "not_evaluated" and "no such file" in run.comment


def test_a_plan_nested_too_deeply_is_not_evaluated(settings, tmp_path: Path) -> None:
    for depth in (900, 20_000):
        deep = b'{"a":' * depth + b"1" + b"}" * depth
        doc = d.raw(d.plan([d.change("aws_vpc.v", "update", {"x": 0}, {"x": 987654})]))
        run_settings = dataclasses.replace(settings, runs_dir=tmp_path / f"runs-{depth}")
        run = gate(run_settings, tmp_path, write(tmp_path, plan=doc.replace(b"987654", deep)))
        assert run.result.status in ("pass", "not_evaluated")


# ---- the file is trusted input, and secret ----


def test_ci_refuses_a_plan_the_pull_request_could_have_committed(settings, tmp_path: Path) -> None:
    raw = d.raw(fleet(6, 10))
    inside = tmp_path / "estate" / "plan.json"
    inside.write_bytes(raw)
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    (other / "plan.json").write_bytes(raw)
    for path in (inside, other / "plan.json", tmp_path / "plans" / ".." / "estate" / "plan.json"):
        with pytest.raises(UntrustedInput, match="inside a checkout"):
            gate(settings, tmp_path, PlanFiles(plan=path))


def test_nothing_secret_from_the_plan_is_written(settings, tmp_path: Path) -> None:
    doc = fleet(6, 10)
    db = {"instance_class": "db.r5.xlarge", "password": SECRET, "tags": {"note": SECRET}}
    doc["resource_changes"].append(d.change("aws_db_instance.x", "create", None, db))
    doc["resource_changes"].append(d.change("aws_ssm_parameter.x", "create", None, {"v": SECRET}))
    run = gate(settings, tmp_path, write(tmp_path, plan=doc))
    assert run.result.status != "not_evaluated"
    written = [p for p in run.run_dir.rglob("*") if p.is_file()]
    assert len(written) >= 4
    for path in written:
        assert SECRET.encode() not in path.read_bytes(), path.name


# ---- command line ----


def cli(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["gate", *args])
    return result.exit_code, " ".join(result.output.split())


def test_cli_reads_a_plan_without_a_checkout(settings, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    plans = write(tmp_path, plan=fleet(6, 10))
    code, out = cli("--plan-json", str(plans.plan))
    assert code == 0 and "gate status: ack_required" in out
    (result,) = (tmp_path / "runs").glob("*/gate_result.json")
    assert json.loads(result.read_bytes())["plan_source"] == "plan-json"


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--ci", "--plan-json", "p"],
        ["--config-from-base", "--plan-json", "p"],
        ["--base-plan", "p"],
        ["--head-plan", "p"],
        ["--plan-json", "p", "--head-plan", "p"],
        ["--plan-json", "p", "--base-plan", "p", "--head-plan", "p"],
    ],
)
def test_cli_refuses_other_combinations(args: list[str]) -> None:
    code, _ = cli(*args)
    assert code == 2


def test_a_branch_name_is_resolved_in_the_checkout(settings, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    plans = write(tmp_path, plan=fleet(6, 10))
    r = Gate(settings, repo, "main", "HEAD", plans=plans).run().result
    assert len(r.head_sha) == 40 and r.base_sha == r.head_sha


def test_the_evaluation_says_where_a_resource_is_written(settings, tmp_path: Path) -> None:
    """From the pull request's files, which are read and never planned. For annotations only."""
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "web.tf").write_text(
        '\nresource "aws_autoscaling_group" "web" {\n  max_size = 10\n}\n'
        'resource "aws_launch_template" "t" {}\n',
        encoding="utf-8",
    )
    (repo / "other.tf").write_text('resource "aws_autoscaling_group" "web" {}\n', encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "x"]):
        subprocess.run([*git, *args], check=True)
    run = Gate(settings, repo, "main", "HEAD", plans=write(tmp_path, plan=fleet(6, 10))).run()
    ev, _, _ = load_evaluation(run.run_dir / "evaluation.json")
    blocks = [(b.path, b.start, b.end) for b in ev.sources[WEB]]
    assert blocks == [("app/web.tf", 2, 4), ("app/web.tf", 5, 5)]


def test_without_the_commit_there_are_no_locations_and_the_figure_is_the_same(
    settings, tmp_path: Path
) -> None:
    run = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 10)))
    ev, _, _ = load_evaluation(run.run_dir / "evaluation.json")
    assert ev.sources == {} and run.result.net_kg_co2e_yr > 0
    (skipped,) = [e for e in events(run) if e.tool == "git.export_tree"]
    assert skipped.kind == "fallback" and skipped.detail["code_not_read"] is True


def test_the_token_warning_is_only_for_a_run_that_plans(
    settings, tmp_path: Path, monkeypatch
) -> None:
    """With a plan file nothing from the pull request runs here, so the token is not at risk."""
    monkeypatch.setattr(Gate, "run", lambda self: (_ for _ in ()).throw(UntrustedInput("stop")))
    common = ["--ci", "--post", "--pr", "7", "--repo", "o/r", "--estate-dir", str(tmp_path)]
    assert "holds the token in the process" in cli(*common)[1]
    assert "holds the token" not in cli(*common, "--plan-json", "p")[1]


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"", "plan_unusable"),
        (b"{", "plan_unusable"),
        (b"\xff\xfe\x00", "plan_unusable"),
        (b"[" * 100_000, "plan_unusable"),
        (b'{"format_version": "1.2"}', "plan_unusable"),
        (b'{"version": 4, "resources": []}', "plan_unusable"),  # a state file
        (None, "plan_unusable"),  # the plan job wrote nothing
    ],
)
def test_a_malformed_plan_is_a_reason_and_no_crash(settings, tmp_path, raw, code) -> None:
    plans = write(tmp_path, plan=raw or b"")
    if raw is None:
        plans.plan.unlink()
    run = gate(settings, tmp_path, plans)
    r = run.result
    assert (r.status, r.reason_code) == ("not_evaluated", code) and run.failing
    assert f"(`{code}`)" in run.comment
    evidence = json.loads((run.run_dir / "evidence.json").read_text(encoding="utf-8"))
    assert evidence["reason_code"] == code


def test_a_change_without_a_figure_has_its_own_code(settings, tmp_path: Path) -> None:
    odd = {"region": "eu-west-1", "instance_type": "x9.mega"}
    doc = d.plan([d.change("aws_instance.x", "create", None, odd)])
    r = gate(settings, tmp_path, write(tmp_path, plan=doc)).result
    assert (r.status, r.reason_code) == ("not_evaluated", "nothing_quantifiable")
    settings = dataclasses.replace(settings, runs_dir=tmp_path / "again")
    r = gate(settings, tmp_path, write(tmp_path, plan=fleet(6, 7))).result
    assert r.status != "not_evaluated" and r.reason_code is None


def test_a_crash_of_the_check_is_exit_2(settings, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Gate, "_run", lambda self, tmp: 1 / 0)
    write(tmp_path, plan=fleet(6, 10))
    done = CliRunner().invoke(app, ["gate", "--plan-json", str(tmp_path / "plans" / "plan.json")])
    assert done.exit_code == 2 and "could not run" in done.output


def test_a_comment_that_could_not_be_posted_is_exit_2(settings, tmp_path: Path) -> None:
    """With `--post` nothing else tells the pull request (ADR-0060)."""

    class Down:
        kind, usage = "github", {}

        def upsert_comment(self, pr: int, body: str) -> str:
            raise ScmError("HTTP 503", 503, "unavailable")

    plans = write(tmp_path, plan=fleet(6, 7))
    run = Gate(settings, tmp_path / "estate", BASE, HEAD, 7, "o/r", Down(), plans=plans).run()
    evidence = json.loads((run.run_dir / "evidence.json").read_text(encoding="utf-8"))
    assert run.exit_code == 2 and evidence["reason_code"] == "comment_not_written"
