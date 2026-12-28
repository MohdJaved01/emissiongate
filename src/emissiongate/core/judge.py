"""From figures to a status: the same steps in the evaluation, in publish and in a replay. Pure."""

from __future__ import annotations

from dataclasses import dataclass

from emissiongate.contracts import GateResult
from emissiongate.core import approval
from emissiongate.core.approval import Dirs
from emissiongate.core.verdict import accepted_status, coverage_gap, verdict


@dataclass(frozen=True)
class Judged:
    result: GateResult  # before anyone accepts
    reason: str | None  # why it is not evaluated
    prior: str  # "pass" if all of it was evaluated
    dirs: Dirs


def judge(result: GateResult, gate_cfg: dict, reason: str | None, whole: bool = True) -> Judged:
    """`reason`: why something was not evaluated, as the run found it. `whole`: False if something
    was not, whatever the reason says. Raises `ValueError` like `verdict`."""
    projections = list(result.projections)
    dirs = approval.directories(result)
    code = result.reason_code if reason else None
    if not reason and (reason := coverage_gap(projections, gate_cfg)):
        code = "low_coverage"
    prior = "pass" if whole and not reason else "not_evaluated"
    status, why, totals = verdict(prior, projections, gate_cfg, dirs)
    judged = result.model_copy(
        update={
            "status": status,
            "reason_code": "nothing_quantifiable" if why else code,
            "net_kg_co2e_yr": totals.net,
            "net_kg_co2e_yr_low": totals.low,
            "net_kg_co2e_yr_high": totals.high,
            "exceeded": approval.reached(status, projections, gate_cfg, dirs),
        }
    )
    return Judged(judged, reason or why, prior, dirs)


def accepted(
    judged: Judged, by: str | None, reason: str | None, how: str | None, not_enough: list[str]
) -> GateResult:
    """The result with what people said. What was not evaluated stays that (ADR-0022)."""
    return judged.result.model_copy(
        update={
            "status": accepted_status(judged.prior) if by else judged.result.status,
            "accepted_by": by,
            "accepted_reason": reason,
            "accepted_how": how,
            "not_accepted": not_enough,
        }
    )
