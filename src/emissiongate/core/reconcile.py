"""Our figure for a month's bill beside AWS's own report (METHODOLOGY §4, ADR-0046). Pure.

Nothing is adjusted to agree. AWS measures its machines and shares the energy out in its own way;
we have only the hours and an assumed load. So the question is whether AWS's figure is in our range.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from emissiongate.contracts import ReconciliationRow
from emissiongate.core import energy
from emissiongate.core import projection as pj
from emissiongate.core.factors import FactorNotFound, Factors

HOURS_PER_MONTH = pj.HOURS_PER_YEAR / 12
Key = tuple[str, str, str]  # month, region, product


@dataclass(frozen=True)
class Usage:
    month: str
    region: str
    product: str
    kind: str  # "instance" or "volume"
    name: str  # its type
    amount: float  # instance-hours, or GB-months


@dataclass
class _Sum:
    kwh: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])  # central, low, high
    rated: float = 0.0
    unrated: float = 0.0


def _kwh(factors: Factors, use: Usage, gate: dict) -> tuple[float, float, float]:
    if use.kind == "volume":
        kwh = energy.storage(factors, use.amount / 1000.0, use.name, HOURS_PER_MONTH).kwh
        return kwh, kwh, kwh
    low, cpu, high = pj.assumed_loads(factors, use.name, gate)
    has_gpu = bool(factors.instance(use.name).value.gpu_count)
    gpu = float(gate["assumed_gpu_utilisation"])

    def at(u_cpu: float, u_gpu: float) -> float:
        return energy.compute(
            factors, use.name, u_cpu, u_gpu if has_gpu else None, use.amount, 1
        ).kwh

    return at(cpu, gpu), at(low, low), at(high, high)


def rows(
    factors: Factors, usage: Iterable[Usage], aws_kg: dict[Key, float], gate: dict
) -> list[ReconciliationRow]:
    """One for each month, region and service on the bill for which we have a grid intensity."""
    sums: dict[Key, _Sum] = {}
    for use in usage:
        if not factors.has_region(use.region) or use.amount <= 0:
            continue
        total = sums.setdefault((use.month, use.region, use.product), _Sum())
        hours = use.amount if use.kind == "instance" else 0.0
        try:
            kwh = _kwh(factors, use, gate)
        except FactorNotFound:
            total.unrated += hours
            continue
        total.rated += hours
        total.kwh = [a + b for a, b in zip(total.kwh, kwh, strict=True)]
    out = []
    for key in sorted(sums):
        month, region, product = key
        intensity = factors.region_g_per_kwh(region).value
        kg, low, high = (energy.kg_co2e(x, intensity) for x in sums[key].kwh)
        aws = aws_kg.get(key)
        out.append(
            ReconciliationRow(
                month=month,
                region=region,
                product=product,  # type: ignore[arg-type]
                kg_co2e=kg,
                kg_co2e_low=low,
                kg_co2e_high=high,
                aws_kg_co2e=aws,
                rated_hours=sums[key].rated,
                unrated_hours=sums[key].unrated,
                inside=None if aws is None else low <= aws <= high,
            )
        )
    return out
