"""Compares the gate's predictions with telemetry after deploy (GATE §7, ADR-0045)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import AwareDatetime, TypeAdapter, ValidationError

from emissiongate.config import Settings
from emissiongate.contracts import (
    Calibration,
    CalibrationRow,
    CalibrationStatus,
    GatePrediction,
    PredictedMachine,
    Projection,
)
from emissiongate.core import calibration
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.ledger import Ledger
from emissiongate.core.methodology import METHODOLOGY_VERSION
from emissiongate.core.policy import Policy
from emissiongate.tools import metrics

STATE = "CALIBRATING"
MAX_BYTES = 20_000_000


class CalibrationError(ValueError):
    """An input cannot be used."""


def _read(path: Path) -> bytes:
    if path.stat().st_size > MAX_BYTES:
        raise CalibrationError(f"{path.name} is too large")
    return path.read_bytes()


def _deployed(path: Path) -> dict[str, datetime]:
    """{commit: when it was deployed}, written by the customer's deploy job."""
    try:
        return TypeAdapter(dict[str, AwareDatetime]).validate_json(_read(path))
    except ValidationError as exc:
        what = exc.errors()[0]["msg"]
        form = '{"commit": "time with a zone"}'
        raise CalibrationError(f"{path.name}: needs {form}: {what}") from exc


def _predictions(folder: Path, ledger: Ledger) -> list[GatePrediction]:
    """One for each pull request and commit: the last, because the gate can run again."""
    last: dict[tuple[str, int, str], GatePrediction] = {}
    for path in sorted(folder.rglob("prediction.json")):
        data = _read(path)
        try:
            found = GatePrediction.model_validate_json(data)
        except ValidationError as exc:
            raise CalibrationError(f"{path.name} is not one of the gate's") from exc
        ledger.append(
            state=STATE,
            kind="tool_call",
            tool="prediction.load",
            detail={"sha256": hashlib.sha256(data).hexdigest(), "head_sha": found.head_sha},
        )
        key = (found.repo, found.pr_number, found.head_sha)
        if key not in last or found.created_at > last[key].created_at:
            last[key] = found
    if not last:
        raise CalibrationError(f"no prediction.json in {folder.name}")
    return [last[k] for k in sorted(last)]


def run(
    settings: Settings,
    policy: Policy,
    predictions: Path,
    deployed_file: Path,
    out: Path,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Calibration:
    now = clock()
    run_id = f"{now.strftime('%Y%m%dT%H%M%SZ')}-calibration"
    ledger = Ledger(out / "ledger.sqlite", run_id, clock)
    try:
        factors = Factors.load(settings.factors_dir / FACTORS_FILE)
        deployed = _deployed(deployed_file)
        rows: list[CalibrationRow] = []
        for prediction in _predictions(predictions, ledger):
            projections = {(p.project, p.address): p for p in prediction.projections}
            for machine in prediction.machines:
                projection = projections.get((machine.project, machine.address))
                if projection is None or not projection.quantified:
                    continue
                rows.append(
                    _row(
                        settings.data_dir,
                        int(policy.thresholds["min_datapoints"]),
                        factors,
                        deployed.get(prediction.head_sha),
                        (prediction, machine, projection),
                        ledger,
                    )
                )
        result = Calibration(
            created_at=now,
            factor_version=factors.version,
            methodology_version=METHODOLOGY_VERSION,
            ledger_run_id=run_id,
            rows=rows,
            summary=calibration.summarise(rows),
        )
        text = result.model_dump_json(indent=1) + "\n"
        ledger.append(
            state=STATE,
            kind="decision",
            payload=result.model_dump(mode="json"),
            detail={
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "compared": sum(s.compared for s in result.summary),
                "not_compared": sum(s.not_compared for s in result.summary),
            },
        )
        (out / "calibration.json").write_text(text, encoding="utf-8", newline="\n")
        return result
    finally:
        ledger.close()


def _row(
    data_dir: Path,
    min_datapoints: int,
    factors: Factors,
    since: datetime | None,
    what: tuple[GatePrediction, PredictedMachine, Projection],
    ledger: Ledger,
) -> CalibrationRow:
    prediction, machine, projection = what

    def without(status: CalibrationStatus, synthetic: bool = False, n: int = 0) -> CalibrationRow:
        return CalibrationRow(
            pr_number=prediction.pr_number,
            head_sha=prediction.head_sha,
            address=machine.address,
            project=machine.project,
            basis=projection.basis,
            status=status,
            datapoints=n,
            synthetic=synthetic,
        )

    if (prediction.factor_version, prediction.methodology_version) != (
        factors.version,
        METHODOLOGY_VERSION,
    ):
        return without("other_version")
    if since is None:
        return without("not_deployed")
    series = metrics.load(data_dir / "metrics", machine.telemetry, synthetic_only=False)
    ledger.append(
        state=STATE,
        kind="tool_call",
        tool="metrics.load",
        detail={"resource_id": machine.telemetry, "found": series is not None},
    )
    if series is None or series["running"] is None:
        return without("no_telemetry")
    measured = calibration.measure(
        series["start"], series["running"], series["cpu"], series["gpu"], since
    )
    if measured is None or measured.datapoints < min_datapoints:
        points = measured.datapoints if measured else 0
        return without("insufficient_data", series["synthetic"], points)
    return calibration.compare(*what, measured, factors, series["synthetic"])
