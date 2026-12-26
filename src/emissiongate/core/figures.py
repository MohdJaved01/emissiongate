"""Every figure of a change, from recorded facts (ADR-0053). Pure.

The gate and a replay both call these two functions, with what `RunInputs` holds. So a stored result
can be made again without the plan, the code or the telemetry it came from.
"""

from __future__ import annotations

from typing import NamedTuple

from emissiongate.contracts import Fact, Projection, SavingFact, Side
from emissiongate.core import energy, fleet, uncertainty
from emissiongate.core import projection as pj
from emissiongate.core.factors import FactorNotFound, Factors
from emissiongate.core.prices import Prices


class Saving(NamedTuple):
    """Of a suggestion, against the pull request."""

    delta: float
    low: float | None  # with the assumed loads
    high: float | None
    factors_low: float | None  # with the other published values
    factors_high: float | None


def state(side: Side | None) -> pj.UnitState | None:
    if side is None or not side.instance_type or not side.region:
        return None
    return pj.UnitState(
        side.instance_type, side.count, side.region, side.hours_per_year, side.copies
    )


def _fleet(side: Side | None) -> fleet.Fleet | None:
    if side is None or not side.region:
        return None
    nodes = tuple(fleet.Nodes(tuple(g.options), g.role) for g in side.nodes)
    return fleet.Fleet(nodes, side.region, side.hours_per_year)


def figure(fact: Fact, factors: Factors, gate: dict, prices: Prices | None) -> Projection:
    """The projection of one resource."""
    if fact.missing:
        found = _none(fact.address, "unknown: " + ", ".join(fact.missing))
    elif fact.kind == "storage":
        found = _storage(fact, factors, prices)
    elif any(side is not None and side.nodes for side in (fact.before, fact.after)):
        found = fleet.project(
            fact.address, _fleet(fact.before), _fleet(fact.after), factors, gate, prices
        )
    else:
        load = fact.observed
        found = pj.project(
            fact.address,
            state(fact.before),
            state(fact.after),
            None if load is None else pj.Observed(load.cpu, load.gpu, load.cpu_p95),
            factors,
            gate,
            prices,
        )
    return found.model_copy(
        update={
            "project": fact.project,
            "environments": fact.environments,
            "environments_known": fact.environments_known,
        }
    )


def saving(fact: SavingFact, of: Projection, factors: Factors, gate: dict) -> Saving:
    """`of`: the projection of the resource that the suggestion changes."""
    before, after = state(fact.before), state(fact.after)
    if before is None or after is None:
        raise ValueError("a suggestion needs a type and a region")
    delta = pj.energy_kg(factors, after, fact.cpu_after, fact.gpu).kg - of.kg_co2e_yr_after
    low = high = None
    if of.basis == "assumed":
        # The band of the head's type on both sides: the work is the same.
        lo_u, _, hi_u = pj.assumed_loads(factors, before.instance_type, gate)
        low = pj.energy_kg(factors, after, lo_u, lo_u).kg - (of.kg_co2e_yr_after_low or 0.0)
        high = pj.energy_kg(factors, after, hi_u, hi_u).kg - (of.kg_co2e_yr_after_high or 0.0)
    f_low, f_high = pj.factor_range(
        factors, (before, fact.cpu_before, fact.gpu), (after, fact.cpu_after, fact.gpu)
    )
    return Saving(delta, low, high, f_low, f_high)


def prices_of(prices: Prices | None, facts: list[Fact]) -> dict | None:
    """The prices these figures could use, and no other: a customer's file has all their rates."""
    if prices is None:
        return None
    types, volumes = set(), set()
    for side in (x for f in facts for x in (f.before, f.after) if x is not None):
        names = [t for g in side.nodes for t, _ in g.options]
        names += [side.instance_type] if side.instance_type else []
        types |= {(side.region, n) for n in names}
        volumes |= {(side.region, side.storage_type)} if side.storage_type else set()
    return prices.of(types, volumes).model_dump(mode="json")


def _none(address: str, reason: str) -> Projection:
    return Projection(
        address=address,
        basis="assumed",
        kg_co2e_yr_before=0.0,
        kg_co2e_yr_after=0.0,
        kwh_yr_delta=0.0,
        usd_yr_delta=None,
        provenance=[],
        quantified=False,
        reason=reason,
    )


def _storage(fact: Fact, factors: Factors, prices: Prices | None) -> Projection:
    def one(u: Side | None) -> tuple[float, float, float | None, tuple]:
        if u is None:
            return 0.0, 0.0, 0.0, ()
        if u.storage_gb is None or u.storage_type is None or not u.region:
            raise ValueError("volume size, type or region unknown")
        gb = u.storage_gb * u.count
        s = energy.storage(factors, gb / 1000.0, u.storage_type)
        i = factors.region_g_per_kwh(u.region)
        price = prices.gb_month(u.region, u.storage_type) if prices else None
        usd = None if price is None else gb * price * 12  # unknown cost, known carbon
        return s.kwh, energy.kg_co2e(s.kwh, i.value), usd, (*s.provenance, i.provenance)

    try:
        bk, bg, bu, bp = one(fact.before)
        hk, hg, hu, hp = one(fact.after)
    except (FactorNotFound, ValueError) as exc:
        return _none(fact.address, str(exc))
    before, after = (u.region if u else None for u in (fact.before, fact.after))
    f_lo, f_hi = uncertainty.around(hg - bg, uncertainty.of_kwh(factors, bk, before, hk, after))
    other = uncertainty.sources(factors, before, after)
    return Projection(
        address=fact.address,
        basis="observed",
        kg_co2e_yr_factors_low=f_lo,
        kg_co2e_yr_factors_high=f_hi,
        kg_co2e_yr_before=bg,
        kg_co2e_yr_after=hg,
        kwh_yr_delta=hk - bk,
        usd_yr_delta=None if hu is None or bu is None else hu - bu,
        provenance=list(dict.fromkeys((*(hp or bp), *other))),
    )
