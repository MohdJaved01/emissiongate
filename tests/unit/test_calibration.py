"""Predicted and measured (METHODOLOGY §3d, ADR-0045). The numbers are golden values of §6."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA
from emissiongate.contracts import CalibrationRow, GatePrediction, PredictedMachine
from emissiongate.core import calibration as cal
from emissiongate.core import projection as pj
from emissiongate.core.factors import Factors
from emissiongate.core.methodology import METHODOLOGY_VERSION
from emissiongate.tools import metrics

GATE = yaml.safe_load((PACKAGE_DATA / "policy.yaml").read_text(encoding="utf-8"))["gate"]
FACTORS = Factors.load()
START = datetime(2026, 11, 1, tzinfo=UTC)
SHA = "a" * 40


def _prediction(**changes: object) -> GatePrediction:
    """Two GPU instances that nobody has measured: 683.517, from 263.097 to 1103.937 (G5)."""
    state = pj.UnitState("g5.2xlarge", 2, "us-east-1", 8760.0)
    doc = {
        "repo": "example/repo",
        "pr_number": 7,
        "head_sha": SHA,
        "base_sha": "b" * 40,
        "created_at": START,
        "factor_version": FACTORS.version,
        "methodology_version": METHODOLOGY_VERSION,
        "projections": [pj.project("aws_autoscaling_group.gpu", None, state, None, FACTORS, GATE)],
        "machines": [
            PredictedMachine(
                address="aws_autoscaling_group.gpu",
                instance_type="g5.2xlarge",
                count=2,
                region="us-east-1",
                hours_per_year=8760.0,
                telemetry="gpu",
            )
        ],
    }
    return GatePrediction(**(doc | changes))  # type: ignore[arg-type]


def test_the_measured_load_gives_the_golden_figure() -> None:
    """G1: one g5.2xlarge at 5% CPU and 4% GPU is 100.371 kg. Two were predicted, one runs."""
    p = _prediction()
    measured = cal.Measured(datapoints=600, u_cpu=0.05, u_gpu=0.04, instances=1.0)
    row = cal.compare(p, p.machines[0], p.projections[0], measured, FACTORS, synthetic=True)
    assert row.observed_kg_co2e_yr == pytest.approx(100.371, abs=5e-4)
    assert row.predicted_kg_co2e_yr == pytest.approx(683.517, abs=5e-4)
    assert row.within_band is False  # below 263.097
    assert row.error_pct == pytest.approx((100.371 - 683.517) / 683.517 * 100, abs=1e-3)


def test_the_assumption_measured_exactly_has_no_error() -> None:
    p = _prediction()
    measured = cal.Measured(600, 0.5, 0.5, 2.0)
    row = cal.compare(p, p.machines[0], p.projections[0], measured, FACTORS, synthetic=True)
    assert row.error_pct == pytest.approx(0) and row.within_band is True


def test_hours_before_the_deploy_do_not_count() -> None:
    """4 hours at 100% before it; then 1 instance at 20%, 3 at 40% and an hour with none."""
    running, cpu = [9, 9, 9, 9, 1, 3, 0], [1.0, 1.0, 1.0, 1.0, 0.2, 0.4, None]
    m = cal.measure(START, running, cpu, None, START + timedelta(hours=3, minutes=1))
    assert m is not None and m.datapoints == 3
    assert m.u_cpu == pytest.approx((0.2 + 3 * 0.4) / 4)
    assert m.instances == pytest.approx(4 / 3)
    assert cal.measure(START, running, cpu, None, START + timedelta(days=9)) is None
    assert cal.measure(START, [1, 1], [None, None], None, START) is None


def test_an_hour_without_a_cpu_value_still_has_its_instances() -> None:
    """Half of the hours one ran. A gap in the CPU values must not make that a third."""
    m = cal.measure(START, [1, 1, 0, 0], [0.5, None, None, None], None, START)
    assert m == cal.Measured(3, 0.5, None, 0.5)


def test_a_machine_that_never_ran_is_a_result() -> None:
    """Left out, it would make the 50% default look better than it is."""
    m = cal.measure(START, [0, 0], [None, None], None, START)
    assert m == cal.Measured(2, 0.0, None, 0.0)
    p = _prediction()
    row = cal.compare(p, p.machines[0], p.projections[0], m, FACTORS, synthetic=True)
    assert (row.observed_kg_co2e_yr, row.error_pct, row.observed_u_cpu) == (0, -100, None)


def test_a_standby_is_added_to_the_series() -> None:
    """db.r5.large, Multi-AZ, at exactly the assumed load: 47.707 kg on both sides."""
    address = "aws_db_instance.main"
    state = pj.UnitState("db.r5.large", 2, "eu-west-1", 8760.0, copies=2)
    machine = PredictedMachine(
        address=address,
        instance_type="db.r5.large",
        count=2,
        copies=2,
        region="eu-west-1",
        hours_per_year=8760.0,
        telemetry="main",
    )
    p = _prediction(
        projections=[pj.project(address, None, state, None, FACTORS, GATE)], machines=[machine]
    )
    measured = cal.Measured(600, 0.5, None, 1.0)
    row = cal.compare(p, machine, p.projections[0], measured, FACTORS, synthetic=True)
    assert row.observed_kg_co2e_yr == pytest.approx(47.707, abs=5e-4)
    assert row.error_pct == pytest.approx(0) and row.observed_instances == 2


def test_hours_after_the_next_change_do_not_count() -> None:
    until = START + timedelta(hours=2)
    m = cal.measure(START, [4, 4, 1, 1], [0.5, 0.5, 0.1, 0.1], None, START, until)
    assert m == cal.Measured(2, 0.5, None, 4.0)


def test_the_summary_is_by_basis_and_counts_what_is_missing() -> None:
    def row(basis: str, status: str, error: float | None, inside: bool | None) -> CalibrationRow:
        return CalibrationRow(
            pr_number=1,
            head_sha=SHA,
            address="a",
            basis=basis,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            error_pct=error,
            within_band=inside,
            synthetic=True,
        )

    rows = [
        row("assumed", "ok", -60.0, True),
        row("assumed", "ok", 20.0, False),
        row("assumed", "ok", -10.0, True),
        row("assumed", "no_telemetry", None, None),
        row("observed", "ok", 5.0, None),
    ]
    observed, assumed = cal.summarise(rows)
    assert (observed.basis, observed.compared, observed.within_band) == ("observed", 1, None)
    assert (assumed.compared, assumed.not_compared, assumed.within_band) == (3, 1, 2)
    assert (assumed.median_error_pct, assumed.median_abs_error_pct) == (-10.0, 20.0)


def _series(folder: Path, name: str = "gpu", hours: int = 600, **changes: object) -> None:
    doc = {
        "synthetic": True,
        "start": START.isoformat(),
        "running": [1] * hours,
        "cpu": [0.05] * hours,
        "gpu": [0.04] * hours,
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(doc | changes), encoding="utf-8")


def _calibrate(tmp: Path, prediction: GatePrediction, monkeypatch, deployed=None):  # type: ignore[no-untyped-def]
    (tmp / "predictions" / "pr-7").mkdir(parents=True, exist_ok=True)
    text = prediction.model_dump_json()
    (tmp / "predictions" / "pr-7" / "prediction.json").write_text(text, encoding="utf-8")
    when = {SHA: START.isoformat()} if deployed is None else deployed
    (tmp / "deployed.json").write_text(json.dumps(when), encoding="utf-8")
    monkeypatch.setenv("EG_DATA_DIR", str(tmp / "data"))
    args = ["calibrate", "--predictions", str(tmp / "predictions")]
    args += ["--deployed", str(tmp / "deployed.json"), "--out", str(tmp / "out")]
    ran = CliRunner().invoke(app, args)
    path = tmp / "out" / "calibration.json"
    return ran, json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_a_file_that_cannot_be_read_leaves_the_directory_free(tmp_path: Path, monkeypatch) -> None:
    _series(tmp_path / "data" / "metrics")
    ran, _ = _calibrate(tmp_path, _prediction(), monkeypatch, {SHA: "yesterday"})
    assert ran.exit_code == 1 and not (tmp_path / "out" / "ledger.sqlite").exists()
    ran, found = _calibrate(tmp_path, _prediction(), monkeypatch)
    assert ran.exit_code == 0 and found


def test_the_command_compares_and_records(tmp_path: Path, monkeypatch) -> None:
    _series(tmp_path / "data" / "metrics")
    ran, found = _calibrate(tmp_path, _prediction(), monkeypatch)
    assert ran.exit_code == 0, ran.output
    (row,) = found["rows"]
    assert row["status"] == "ok" and row["observed_kg_co2e_yr"] == pytest.approx(100.371, abs=5e-4)
    assert found["factor_version"] == FACTORS.version and found["ledger_run_id"]
    assert found["ledger_event_id"] and found["tier"] == "annual"
    # The ledger there is of this run: a second one needs a directory of its own (ADR-0052).
    before = (tmp_path / "out" / "evidence.json").read_bytes()
    again, _ = _calibrate(tmp_path, _prediction(), monkeypatch)
    assert again.exit_code == 1 and "name a new directory" in " ".join(again.output.split())
    assert (tmp_path / "out" / "evidence.json").read_bytes() == before
    assert (tmp_path / "out" / "ledger.sqlite").exists()
    assert "synthetic" in ran.output and "0 of 1 inside the range" in ran.output


@pytest.mark.parametrize(
    ("case", "status"),
    [
        ("no series", "no_telemetry"),
        ("short", "insufficient_data"),
        ("not deployed", "not_deployed"),
        ("old factors", "other_version"),
        ("old rules", "other_version"),
    ],
)
def test_what_cannot_be_compared_is_listed_with_its_reason(
    tmp_path: Path, monkeypatch, case: str, status: str
) -> None:
    if case != "no series":
        _series(tmp_path / "data" / "metrics", hours=499 if case == "short" else 600)
    changes = {"old factors": {"factor_version": "x"}, "old rules": {"methodology_version": "1.0"}}
    deployed = {} if case == "not deployed" else None
    prediction = _prediction(**changes.get(case, {}))
    ran, found = _calibrate(tmp_path, prediction, monkeypatch, deployed)
    assert ran.exit_code == 0, ran.output
    assert [r["status"] for r in found["rows"]] == [status]
    assert found["rows"][0]["observed_kg_co2e_yr"] is None


def test_a_later_deploy_of_the_same_resource_ends_the_window(tmp_path: Path, monkeypatch) -> None:
    later = "c" * 40
    folder = tmp_path / "predictions" / "pr-8"
    folder.mkdir(parents=True)
    second = _prediction(pr_number=8, head_sha=later)
    (folder / "prediction.json").write_text(second.model_dump_json(), encoding="utf-8")
    _series(tmp_path / "data" / "metrics", hours=700)
    deployed = {SHA: START.isoformat(), later: (START + timedelta(hours=100)).isoformat()}
    ran, found = _calibrate(tmp_path, _prediction(), monkeypatch, deployed)
    assert ran.exit_code == 0, ran.output
    by_pr = {r["pr_number"]: (r["status"], r["datapoints"]) for r in found["rows"]}
    assert by_pr == {7: ("insufficient_data", 100), 8: ("ok", 600)}


@pytest.mark.parametrize("changes", [{"gpu": None}, {"cpu": [1.5] * 600}], ids=["no gpu", "bad"])
def test_one_unusable_series_is_listed_and_stops_nothing(
    tmp_path: Path, monkeypatch, changes: dict
) -> None:
    """Without a GPU series, the CPU load would have been taken for the GPU's."""
    _series(tmp_path / "data" / "metrics", **changes)
    ran, found = _calibrate(tmp_path, _prediction(), monkeypatch)
    assert ran.exit_code == 0, ran.output
    assert [r["status"] for r in found["rows"]] == ["unusable_telemetry"]


def test_a_resource_without_a_machine_is_listed(tmp_path: Path, monkeypatch) -> None:
    _, found = _calibrate(tmp_path, _prediction(machines=[]), monkeypatch)
    assert [r["status"] for r in found["rows"]] == ["not_comparable"]
    assert found["summary"][0]["not_compared"] == 1


def test_a_time_without_a_zone_is_refused(tmp_path: Path, monkeypatch) -> None:
    ran, found = _calibrate(tmp_path, _prediction(), monkeypatch, {SHA: "2026-11-01T10:00:00"})
    assert ran.exit_code == 1 and found is None


@pytest.mark.parametrize(
    "changes",
    [
        {"synthetic": "yes"},
        {"synthetic": None},
        {"start": "2026-11-01T00:00:00"},
        {"start": "9999-12-31T00:00:00Z"},
        {"cpu": [0.1]},
        {"cpu": [1.5] * 600},
        {"cpu": None},
        {"gpu": [None] * 600},
        {"running": [-1] * 600},
        {"interval_hours": 24},
    ],
)
def test_a_series_that_does_not_fit_is_refused(tmp_path: Path, changes: dict) -> None:
    _series(tmp_path, **changes)
    with pytest.raises(metrics.MetricsError):
        metrics.load(tmp_path, "gpu", synthetic_only=False)


def test_only_the_gate_reads_a_customers_series(tmp_path: Path) -> None:
    _series(tmp_path, synthetic=False)
    assert metrics.load(tmp_path, "gpu", synthetic_only=False) is not None
    with pytest.raises(metrics.MetricsError, match="synthetic"):
        metrics.load(tmp_path, "gpu")  # the sweep, until E11
