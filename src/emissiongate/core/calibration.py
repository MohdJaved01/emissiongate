"""Was the gate right? Its prediction beside what was measured after deploy (METHODOLOGY §3d). Pure.

Both sides use the same factors, so an error here is of the load and of the number of instances,
never of the coefficients. A prediction made with other factors or rules is not compared.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from typing import get_args

from emissiongate.contracts import (
    CalibrationRow,
    CalibrationSummary,
    GatePrediction,
    PredictedMachine,
    Projection,
    UtilisationBasis,
)
from emissiongate.core import projection as pj
from emissiongate.core.factors import Factors


@dataclass(frozen=True)
class Measured:
    datapoints: int  # hours since the deploy that have a value
    u_cpu: float
    u_gpu: float | None
    instances: float  # mean over the hours, those with none included


def measure(
    start: datetime,
    running: Sequence[float],
    cpu: Sequence[float | None],
    gpu: Sequence[float | None] | None,
    since: datetime,
    until: datetime | None = None,
) -> Measured | None:
    """The load between the two times, each hour weighted by its instances. None: not known."""

    def inside(i: int) -> bool:
        at = start + timedelta(hours=i)
        return at >= since and (until is None or at + timedelta(hours=1) <= until)

    hours = [i for i in range(len(running)) if inside(i)]
    known = [(i, running[i], cpu[i]) for i in hours if running[i] == 0 or cpu[i] is not None]
    weight = sum(n for _, n, _ in known)
    if not known:
        return None
    if not weight:  # it never ran: that is a result
        return Measured(len(known), 0.0, None if gpu is None else 0.0, 0.0)
    u_gpu = None
    if gpu is not None:
        u_gpu = sum((gpu[i] or 0.0) * n for i, n, _ in known if n) / weight
    return Measured(
        datapoints=len(known),
        u_cpu=sum((u or 0.0) * n for _, n, u in known if n) / weight,
        u_gpu=u_gpu,
        instances=sum(running[i] for i in hours) / len(hours),
    )


def compare(
    prediction: GatePrediction,
    machine: PredictedMachine,
    projection: Projection,
    measured: Measured,
    factors: Factors,
    synthetic: bool,
) -> CalibrationRow:
    instances = measured.instances * machine.copies  # the series does not count a standby
    state = pj.UnitState(machine.instance_type, 1, machine.region, instances * pj.HOURS_PER_YEAR)
    observed = pj.energy_kg(factors, state, measured.u_cpu, measured.u_gpu).kg
    predicted = projection.kg_co2e_yr_after
    low, high = projection.kg_co2e_yr_after_low, projection.kg_co2e_yr_after_high
    return CalibrationRow(
        pr_number=prediction.pr_number,
        head_sha=prediction.head_sha,
        address=machine.address,
        project=machine.project,
        basis=projection.basis,
        status="ok",
        predicted_kg_co2e_yr=predicted,
        predicted_low=low,
        predicted_high=high,
        observed_kg_co2e_yr=observed,
        observed_u_cpu=measured.u_cpu if instances else None,
        observed_instances=instances,
        datapoints=measured.datapoints,
        within_band=low <= observed <= high if low is not None and high is not None else None,
        error_pct=(observed - predicted) / predicted * 100 if predicted else None,
        synthetic=synthetic,
    )


def summarise(rows: Sequence[CalibrationRow]) -> list[CalibrationSummary]:
    """One line for each basis. Medians: one resource that is far off would hide the rest."""
    out = []
    for basis in get_args(UtilisationBasis):
        mine = [r for r in rows if r.basis == basis]
        ok = [r for r in mine if r.status == "ok"]
        if not mine:
            continue
        errors = [r.error_pct for r in ok if r.error_pct is not None]
        loads = [r.observed_u_cpu for r in ok if r.observed_u_cpu is not None]
        out.append(
            CalibrationSummary(
                basis=basis,
                compared=len(ok),
                not_compared=len(mine) - len(ok),
                within_band=sum(r.within_band is True for r in ok) if basis == "assumed" else None,
                median_error_pct=median(errors) if errors else None,
                median_abs_error_pct=median(map(abs, errors)) if errors else None,
                median_u_cpu=median(loads) if loads else None,
            )
        )
    return out
