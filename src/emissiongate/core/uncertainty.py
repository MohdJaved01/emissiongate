"""How far a figure moves with the other published values (METHODOLOGY §3c, ADR-0042). Pure.

Cloud Carbon Footprint gives no error for its coefficients, and none is made up here. Two things
are known, and both are published values:

- a type may run on several processors, or on one that CCF does not rate, for which it takes the
  average of those it does. The range covers each of them;
- for most regions there is a second grid intensity: Ember's, or in the US EPA's for a smaller part
  of the grid than CCF takes. The range covers both, each time with the same source on both sides
  of the change.

The load is not varied: `projection.py` and `fleet.py` do that for a load nobody has measured. A
range of no width means that no other published value fits both sides. It never means an exact
figure.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from emissiongate.contracts import Provenance
from emissiongate.core import energy
from emissiongate.core.factors import Factors, Sourced

Range = tuple[float, float]
# The side that is not there: it has no energy, so any intensity gives nothing.
ABSENT = Sourced(0.0, Provenance(source="none", version="none", tier="annual"))


@dataclass(frozen=True)
class Load:
    """`count` of a type at one load. `share` is 1/n where it is one of n types that may run."""

    instance_type: str
    count: int
    hours: float
    u_cpu: float
    u_gpu: float | None
    share: float = 1.0


def _options(factors: Factors, load: Load) -> list[float]:
    """kWh a year, one for each processor that the type may run on."""
    spec = factors.instance(load.instance_type).value
    gpu = load.u_gpu if spec.gpu_count else None
    return [
        load.share
        * energy.compute(
            factors, load.instance_type, load.u_cpu, gpu, load.hours, load.count, cpu_watts=watts
        ).kwh
        for watts in factors.cpu_options(load.instance_type).value
    ]


def _paired(factors: Factors, before: list[Load], after: list[Load]) -> bool:
    """Whether both sides run the same processors, so that which one it is, is one unknown."""

    def kind(load: Load) -> tuple[tuple[str, ...], str]:
        spec = factors.instance(load.instance_type).value
        # "Unknown" names no processor: two families that both have it are not the same one.
        return spec.processors, "" if spec.rated else spec.family

    if sorted(x.instance_type for x in before) == sorted(x.instance_type for x in after):
        return True
    return len(before) == len(after) == 1 and kind(before[0]) == kind(after[0])


def _one_source(values: list[Sourced[float] | None]) -> bool:
    """Whether every side has a value, and all are from one source, so that they can be compared."""
    if any(v is None for v in values):
        return False
    names = {v.provenance.source.partition("@")[0] for v in values if v not in (None, ABSENT)}
    return len(names) <= 1


def _grids(
    factors: Factors, region_before: str | None, region_after: str | None
) -> list[tuple[float, float]]:
    """(before, after) g/kWh from each source that has every region of the change. A move between
    the US and elsewhere has only the first: EPA has no other country, and Ember another method."""

    regions = (region_before, region_after)

    def pair(of: Callable[[str], Sourced[float] | None]) -> tuple[float, float] | None:
        values = [of(r) if r is not None else ABSENT for r in regions]
        if not _one_source(values):
            return None
        before, after = (v.value for v in values)  # type: ignore[union-attr]
        return before, after

    found = [pair(factors.region_g_per_kwh), pair(factors.other_g_per_kwh)]
    return [x for x in found if x is not None]


def of_load(
    factors: Factors,
    groups: list[tuple[list[Load], list[Load]]],
    region_before: str | None,
    region_after: str | None,
) -> Range:
    """Range of a change in kgCO2e a year. `groups` has the two sides of each group of nodes."""
    kwh = []
    for before, after in groups:
        if _paired(factors, before, after):
            before = sorted(before, key=lambda x: x.instance_type)
            after = sorted(after, key=lambda x: x.instance_type)
            kwh += [
                list(zip(_options(factors, b), _options(factors, a), strict=True))
                for b, a in zip(before, after, strict=True)
            ]
            continue
        # Nothing ties them together, so every pair can be: the ends of each are enough.
        kwh += [[(k, 0.0) for k in _options(factors, b)] for b in before]
        kwh += [[(0.0, k) for k in _options(factors, a)] for a in after]
    lows, highs = [], []
    for g_before, g_after in _grids(factors, region_before, region_after):
        kg = [[(a * g_after - b * g_before) / energy.G_PER_KG for b, a in x] for x in kwh]
        lows.append(sum(min(x) for x in kg))
        highs.append(sum(max(x) for x in kg))
    return min(lows), max(highs)


def of_kwh(
    factors: Factors,
    kwh_before: float,
    region_before: str | None,
    kwh_after: float,
    region_after: str | None,
) -> Range:
    """The same for energy that depends on no processor: storage."""
    kg = [
        (kwh_after * a - kwh_before * b) / energy.G_PER_KG
        for b, a in _grids(factors, region_before, region_after)
    ]
    return min(kg), max(kg)


def around(value: float, found: Range) -> Range:
    """The range with the figure itself in it: floating point can leave it a hair outside."""
    return min(value, found[0]), max(value, found[1])


def sources(factors: Factors, *regions: str | None) -> tuple[Provenance, ...]:
    """Where the second grid figure is from, if one was used."""
    found = [factors.other_g_per_kwh(r) for r in regions if r is not None]
    if not found or not _one_source(found):
        return ()
    return tuple(dict.fromkeys(x.provenance for x in found if x is not None))
