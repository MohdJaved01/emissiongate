"""What a period with the gate came to, in numbers alone (docs/PILOT.md, ADR-0065). Pure.

It counts and adds up what finished runs recorded, and makes no figure of its own. What was proposed
and what was merged are never added together, and nothing is a saving because it was suggested.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from emissiongate.contracts import GateResult, GateSuggestion, PilotSummary, Totals

NEEDED = ("ack_required", "accepted")
OPEN = ("ack_required", "not_evaluated")  # nobody accepted it, or nobody knows
GRID_TIERS = {"live", "snapshot", "annual"}


class PilotError(ValueError):
    """These runs do not belong in one summary."""


@dataclass(frozen=True)
class Run:
    """What one publish run of the gate says, without what is of no use here."""

    at: datetime
    repo: str
    pr: int
    evidence_sha256: str
    factors: str
    code: str | None = None
    result: GateResult | None = None  # None: it published none
    seconds: float | None = None  # of the evaluation


@dataclass
class _Sum:
    kg: list[float] = field(default_factory=list)
    low: list[float] = field(default_factory=list)
    high: list[float] = field(default_factory=list)

    def add(self, kg: float, low: float | None, high: float | None) -> None:
        """A suggestion's `low` and `high` are at the low and the high load, where a saving is the
        larger one. So each is sorted before it is added (METHODOLOGY §3b)."""
        values = [kg if v is None else v for v in (kg, low, high)]
        self.kg.append(kg)
        self.low.append(min(values))
        self.high.append(max(values))

    def total(self) -> Totals:
        kg, low, high = (math.fsum(x) for x in (self.kg, self.low, self.high))
        return Totals(count=len(self.kg), kg_co2e_yr=kg, kg_co2e_yr_low=low, kg_co2e_yr_high=high)


def percentile(values: Iterable[float], share: float) -> float | None:
    """The nearest-rank percentile: a value that was there, never one between two."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)] if ordered else None


def _has_it(result: GateResult, before: GateResult, s: GateSuggestion) -> bool:
    """Whether a later commit has the state that a suggestion described: the same resource, with
    the figure that the suggestion promised. A change by hand that comes to the same counts too."""
    key = (s.project, s.address)
    then = next((p for p in before.projections if (p.project, p.address) == key), None)
    now = next((p for p in result.projections if (p.project, p.address) == key), None)
    if then is None or now is None or not now.quantified:
        return False
    promised = then.kg_co2e_yr_after + s.kg_co2e_yr_delta_vs_head
    return math.isclose(now.kg_co2e_yr_after, promised, rel_tol=1e-9, abs_tol=1e-9)


def _followed(result: GateResult, done: list[GateResult], into: _Sum) -> int:
    """Add up the suggestions of other commits that `result` has, once for each resource."""
    found: dict[tuple[str, str], GateSuggestion] = {}
    for r in done:
        for s in r.suggestions if r.head_sha != result.head_sha else ():
            if _has_it(result, r, s):
                found[s.project, s.address] = s
    for s in found.values():
        into.add(s.kg_co2e_yr_delta_vs_head, s.kg_co2e_yr_delta_low, s.kg_co2e_yr_delta_high)
    return len(found)


def _net(result: GateResult, up: _Sum, down: _Sum) -> None:
    kg = result.net_kg_co2e_yr
    if result.status != "not_evaluated" and kg:
        (up if kg > 0 else down).add(kg, result.net_kg_co2e_yr_low, result.net_kg_co2e_yr_high)


def _one_origin(runs: list[Run]) -> str | None:
    origins = {r.result.data_origin for r in runs if r.result}
    if len(origins) > 1:
        said = ", ".join(sorted(o or "not declared" for o in origins))
        raise PilotError(f"the runs have different data origins ({said}); summarise each alone")
    return next(iter(origins), None)


def summarise(runs: Iterable[Run], merged: Mapping[int, str] | None = None) -> PilotSummary:
    """`merged`: the last commit of each merged pull request, by number. Without it, nothing is said
    about what was merged."""
    ordered = sorted({r.evidence_sha256: r for r in runs}.values(), key=lambda r: (r.at, r.pr))
    if not ordered:
        raise PilotError("there is no publish run of the gate among them")
    if merged is not None and len({r.repo for r in ordered}) > 1:
        raise PilotError("the merged pull requests are of one repository, and the runs of several")
    origin = _one_origin(ordered)

    pulls: dict[tuple[str, int], list[Run]] = {}
    for r in ordered:
        if r.pr:
            pulls.setdefault((r.repo, r.pr), []).append(r)

    last: Counter[str] = Counter()
    needed = accepted = break_glass = with_offer = with_taken = 0
    relevant = quantified = not_assessed = 0
    increases, decreases, offered, taken = _Sum(), _Sum(), _Sum(), _Sum()
    merged_up, merged_down, merged_taken = _Sum(), _Sum(), _Sum()
    merged_with = merged_without = merged_open = 0

    for (_, number), of in sorted(pulls.items()):
        done = [r.result for r in of if r.result]
        head = (merged or {}).get(number)
        at_merge = next((r for r in reversed(done) if r.head_sha == head), None)
        if head:
            merged_with += at_merge is not None
            merged_without += at_merge is None
            merged_open += at_merge is not None and at_merge.status in OPEN
        if not done:
            last["no_result"] += 1
            continue
        final = done[-1]
        last[final.status] += 1
        needed += any(r.status in NEEDED for r in done)
        accepted += final.status == "accepted"
        break_glass += any(r.accepted_how == "break_glass" for r in done)
        quantified += sum(p.quantified for p in final.projections)
        relevant += len(final.projections)
        not_assessed += sum(
            not c.carbon_relevant and c.change != "unchanged" for c in final.changes
        )

        _net(final, increases, decreases)
        if at_merge:
            _net(at_merge, merged_up, merged_down)

        # Suggestions for one resource exclude each other, so only its best one counts.
        best: dict[tuple[str, str], GateSuggestion] = {}
        for r in done:
            mine: dict[tuple[str, str], GateSuggestion] = {}
            for s in r.suggestions:
                key = (s.project, s.address)
                old = mine.get(key)
                if old is None or s.kg_co2e_yr_delta_vs_head < old.kg_co2e_yr_delta_vs_head:
                    mine[key] = s
            best |= mine
        for s in best.values():
            offered.add(s.kg_co2e_yr_delta_vs_head, s.kg_co2e_yr_delta_low, s.kg_co2e_yr_delta_high)
        with_offer += bool(best)

        with_taken += _followed(final, done, taken) > 0
        if at_merge:
            _followed(at_merge, done, merged_taken)

    seconds = [r.seconds for r in ordered if r.seconds is not None]
    results = [r.result for r in ordered if r.result]
    hashes = "\n".join(sorted(r.evidence_sha256 for r in ordered))
    return PilotSummary(
        first_run=ordered[0].at,
        last_run=ordered[-1].at,
        runs=len(ordered),
        runs_sha256=hashlib.sha256(hashes.encode()).hexdigest(),
        repositories=len({r.repo for r in ordered}),
        data_origin=origin,
        methodology_versions=sorted({r.methodology_version for r in results} - {""}),
        factors_versions=sorted({r.factors for r in ordered} - {""}),
        grid_tiers=sorted(
            {v.tier for r in results for p in r.projections for v in p.provenance} & GRID_TIERS
        ),
        reasons=dict(sorted(Counter(r.code for r in ordered if r.code).items())),
        seconds_p50=percentile(seconds, 0.5),
        seconds_p95=percentile(seconds, 0.95),
        pull_requests=len(pulls),
        last_status=dict(sorted(last.items())),
        needed_acknowledgement=needed,
        accepted=accepted,
        break_glass=break_glass,
        resources_measurable=relevant,
        resources_quantified=quantified,
        resources_not_assessed=not_assessed,
        with_suggestions=with_offer,
        with_suggestions_taken=with_taken,
        proposed_increases=increases.total(),
        proposed_decreases=decreases.total(),
        suggestions_offered=offered.total(),
        suggestions_taken=taken.total(),
        merged=None if merged is None else merged_with + merged_without,
        merged_without_result=None if merged is None else merged_without,
        merged_open=None if merged is None else merged_open,
        merged_increases=None if merged is None else merged_up.total(),
        merged_decreases=None if merged is None else merged_down.total(),
        merged_suggestions=None if merged is None else merged_taken.total(),
    )
