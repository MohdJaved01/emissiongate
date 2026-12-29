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
from emissiongate.core import calibration, telemetry
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.ledger import Ledger
from emissiongate.core.methodology import GATE_VERSIONS, METHODOLOGY_VERSION
from emissiongate.core.policy import Policy
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.evidence import About
from emissiongate.tools import metrics

STATE = "CALIBRATING"
MAX_BYTES = 20_000_000


class CalibrationError(ValueError):
    """An input cannot be used."""


def _read(path: Path) -> bytes:
    if path.stat().st_size > MAX_BYTES:
        raise CalibrationError(f"{path.name} is too large")
    return path.read_bytes()


Read = list[tuple[str, dict]]  # what was read, for the ledger: the tool and its details


def _deployed(path: Path, read: Read) -> dict[str, datetime]:
    """{commit: when it was deployed}, written by the customer's deploy job."""
    data = _read(path)
    read.append(("deployed.load", {"sha256": hashlib.sha256(data).hexdigest()}))
    try:
        return TypeAdapter(dict[str, AwareDatetime]).validate_json(data)
    except ValidationError as exc:
        what = exc.errors()[0]["msg"]
        form = '{"commit": "time with a zone"}'
        raise CalibrationError(f"{path.name}: needs {form}: {what}") from exc


def _predictions(folder: Path, read: Read) -> list[GatePrediction]:
    """One for each pull request and commit: the last, because the gate can run again."""
    last: dict[tuple[str, int, str], GatePrediction] = {}
    for path in sorted(folder.rglob("prediction.json")):
        data = _read(path)
        try:
            found = GatePrediction.model_validate_json(data)
        except ValidationError as exc:
            raise CalibrationError(f"{path.name} is not one of the gate's") from exc
        detail = {"sha256": hashlib.sha256(data).hexdigest(), "head_sha": found.head_sha}
        read.append(("prediction.load", detail))
        key = (found.repo, found.pr_number, found.head_sha)
        if key not in last or found.created_at > last[key].created_at:
            last[key] = found
    if not last:
        raise CalibrationError(f"no prediction.json in {folder.name}")
    return [last[k] for k in sorted(last)]


def _changes(
    predictions: list[GatePrediction], deployed: dict[str, datetime]
) -> dict[tuple[str, str, str], list[datetime]]:
    """When each resource was changed: what was predicted for it before that is over."""
    out: dict[tuple[str, str, str], list[datetime]] = {}
    for prediction in predictions:
        for p in prediction.projections:
            times = out.setdefault((prediction.repo, p.project, p.address), [])
            if prediction.head_sha in deployed:
                times.append(deployed[prediction.head_sha])
    return out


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
    if (out / "ledger.sqlite").exists():  # a chain is of one run
        raise CalibrationError(f"{out} has the result of another run; name a new directory")
    # Before the ledger, so that a file that cannot be read leaves nothing in the directory.
    factors = Factors.load(settings.factors_dir / FACTORS_FILE)
    read: Read = []
    deployed = _deployed(deployed_file, read)
    found = _predictions(predictions, read)
    ledger = Ledger(out / "ledger.sqlite", run_id, clock)
    try:
        for tool, detail in read:
            ledger.append(state=STATE, kind="tool_call", tool=tool, detail=detail)
        points = int(policy.thresholds["min_datapoints"])
        rows: list[CalibrationRow] = []
        changes = _changes(found, deployed)
        for prediction in found:
            machines = {(m.project, m.address): m for m in prediction.machines}
            for p in prediction.projections:
                if not p.quantified or p.kg_co2e_yr_after == 0:
                    continue  # nothing was predicted, or nothing is left to measure
                since = deployed.get(prediction.head_sha)
                later = [
                    t
                    for t in changes[prediction.repo, p.project, p.address]
                    if since is not None and t > since
                ]
                window = (since, min(later, default=None))
                machine = machines.get((p.project, p.address))
                rows.append(
                    _row(
                        settings.data_dir, points, factors, window, (prediction, machine, p), ledger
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
        event = ledger.append(
            state=STATE,
            kind="decision",
            payload=result.model_dump(mode="json"),
            detail={
                "factor_version": factors.version,
                "methodology_version": METHODOLOGY_VERSION,
                "tier": result.tier,
                "compared": sum(s.compared for s in result.summary),
                "not_compared": sum(s.not_compared for s in result.summary),
            },
        )
        result = result.model_copy(update={"ledger_event_id": event.seq})
        text = result.model_dump_json(indent=1) + "\n"
        (out / "calibration.json").write_text(text, encoding="utf-8", newline="\n")
        # The directory is the user's choice, so only what this run wrote is listed.
        names = ("ledger.sqlite", "blobs", "calibration.json")
        evidence.seal(ledger, "calibrate", settings, now, About("done"), factors, names)
        return result
    finally:
        ledger.close()


def _row(
    data_dir: Path,
    min_datapoints: int,
    factors: Factors,
    window: tuple[datetime | None, datetime | None],
    what: tuple[GatePrediction, PredictedMachine | None, Projection],
    ledger: Ledger,
) -> CalibrationRow:
    prediction, machine, projection = what
    since, until = window

    def without(status: CalibrationStatus, synthetic: bool = False, n: int = 0) -> CalibrationRow:
        return CalibrationRow(
            pr_number=prediction.pr_number,
            head_sha=prediction.head_sha,
            address=projection.address,
            project=projection.project,
            basis=projection.basis,
            status=status,
            datapoints=n,
            synthetic=synthetic,
        )

    same = prediction.factor_version == factors.version
    if not same or prediction.methodology_version not in GATE_VERSIONS:
        return without("other_version")
    if machine is None:
        return without("not_comparable")
    if since is None:
        return without("not_deployed")
    series, problem = None, None
    keys = telemetry.keys(
        machine.address, machine.project, machine.telemetry, alone=not machine.project
    )
    try:
        _, series = metrics.find(data_dir / "metrics", keys)
        gpus = factors.instance(machine.instance_type).value.gpu_count
        if series and series["running"] is not None and gpus and series["gpu"] is None:
            problem = "no gpu series, and the type has a GPU"
    except metrics.MetricsError as exc:
        problem = str(exc)
    ledger.append(
        state=STATE,
        kind="tool_call",
        tool="metrics.load",
        detail={
            "resource_id": machine.address,
            "found": series is not None or problem is not None,
            "problem": problem,
        },
    )
    if problem:
        return without("unusable_telemetry", bool(series and series["synthetic"]))
    if series is None or series["running"] is None:
        return without("no_telemetry")
    measured = calibration.measure(
        series["start"], series["running"], series["cpu"], series["gpu"], since, until
    )
    if measured is None or measured.datapoints < min_datapoints:
        points = measured.datapoints if measured else 0
        return without("insufficient_data", series["synthetic"], points)
    return calibration.compare(
        prediction, machine, projection, measured, factors, series["synthetic"]
    )
