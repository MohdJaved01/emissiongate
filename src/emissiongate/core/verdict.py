"""Gate verdict (GATE §3): the net carbon delta of a pull request and the status it earns.

Shared by the evaluate step and the publish step, so the privileged step re-derives the status from
the projections with its own trusted policy instead of trusting a status it was handed
(THREAT_MODEL B5). Acknowledgement is not decided here; it needs server-side records.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from emissiongate.contracts import Projection
from emissiongate.core.approval import WARN, Dirs, exceeded

INPUT_STATUSES = frozenset({"pass", "not_evaluated"})
CONCLUSIONS = {
    "pass": "success",
    "pass_with_warning": "success",
    "accepted": "success",
    "ack_required": "failure",
}
NOT_EVALUATED_CONCLUSIONS = frozenset({"neutral", "failure"})


@dataclass(frozen=True)
class Totals:
    net: float
    low: float
    high: float


def _band(p: Projection, which: str) -> float:
    delta = getattr(p, f"kg_co2e_yr_delta_{which}")
    if delta is not None:
        return delta
    after = getattr(p, f"kg_co2e_yr_after_{which}")
    before = getattr(p, f"kg_co2e_yr_before_{which}")
    a = p.kg_co2e_yr_after if after is None else after
    b = p.kg_co2e_yr_before if before is None else before
    return a - b


def totals(projections: list[Projection]) -> Totals:
    """Net kgCO2e/yr over quantified rows, and its range: the sum of each row's lowest and of each
    row's highest change. The rows need not have the same load, so one that saves most at a high
    load and one that adds most at a high load do not cancel."""
    rows = []
    for p in projections:
        if p.quantified:
            net = p.kg_co2e_yr_after - p.kg_co2e_yr_before
            rows.append((net, _band(p, "low"), _band(p, "high")))
    return Totals(sum(r[0] for r in rows), sum(min(r) for r in rows), sum(max(r) for r in rows))


def factor_range(projections: list[Projection]) -> tuple[float, float] | None:
    """The net change with the other published values (core/uncertainty.py), or None: there are none
    for any of its resources. A resource without one counts with its figure."""
    low = high = 0.0
    for p in projections:
        if p.quantified:
            net = p.kg_co2e_yr_after - p.kg_co2e_yr_before
            low += net if p.kg_co2e_yr_factors_low is None else p.kg_co2e_yr_factors_low
            high += net if p.kg_co2e_yr_factors_high is None else p.kg_co2e_yr_factors_high
    return (low, high) if high - low > 1e-9 else None


def coverage_gap(projections: list[Projection], gate_cfg: dict) -> str | None:
    """Why too little of a change has a figure for the policy, or None (`gate.min_coverage`)."""
    least = float(gate_cfg.get("min_coverage") or 0.0)
    done = sum(p.quantified for p in projections)
    if not done or done >= least * len(projections) - 1e-9:  # none at all has its own reason
        return None
    return (
        f"{done} of {len(projections)} changed resources have a figure, and the policy asks for "
        f"{least:.0%} (gate.min_coverage)"
    )


def verdict(
    prior: str, projections: list[Projection], gate_cfg: dict, dirs: Dirs | None = None
) -> tuple[str, str | None, Totals]:
    """(status, reason, totals). `prior` is "pass" (evaluated) or "not_evaluated". `dirs` says where
    each project is, for the rules of a path (core/approval.py).

    Thresholds are inclusive and come from `policy.yaml -> gate`; a missing key or a
    non-finite total raises.
    """
    dirs = dirs or {}
    if prior not in INPUT_STATUSES:
        raise ValueError(f"verdict input status must be pass or not_evaluated, got {prior!r}")
    t = totals(projections)
    if not all(math.isfinite(x) for x in (t.net, t.low, t.high)):
        # NaN compares false with every threshold, which would read as a pass.
        raise ValueError("projection totals are not finite")
    over = t.net >= float(gate_cfg["ack_kg_co2e_yr"]) or bool(exceeded(projections, gate_cfg, dirs))
    if prior != "pass":
        # Of several projects some were not evaluated (GATE §3c). What the others add still needs a
        # human: with a neutral `not_evaluated_conclusion` a broken project would hide it.
        return ("ack_required" if over else prior), None, t
    if not projections:
        return prior, None, t
    if not any(p.quantified for p in projections):
        return "not_evaluated", "nothing quantifiable", t
    if over:
        return "ack_required", None, t
    if t.net >= float(gate_cfg["warn_kg_co2e_yr"]) or exceeded(projections, gate_cfg, dirs, WARN):
        return "pass_with_warning", None, t
    return "pass", None, t


def accepted_status(prior: str) -> str:
    """The status once a human has accepted the increase. What was not evaluated is not accepted."""
    return "accepted" if prior == "pass" else prior


def conclusion(status: str, gate_cfg: dict) -> str:
    """Check conclusion for a status: success, failure or neutral.

    "not evaluated" follows `policy.yaml -> gate.not_evaluated_conclusion`. A missing key fails
    closed, because GitHub counts `neutral` as passing a required check; an unknown value raises.
    """
    if status != "not_evaluated":
        return CONCLUSIONS[status]
    value = gate_cfg.get("not_evaluated_conclusion", "failure")
    if value not in NOT_EVALUATED_CONCLUSIONS:
        raise ValueError(f"gate.not_evaluated_conclusion must be neutral or failure, got {value!r}")
    return str(value)
