"""What a resource runs, when that is more than one kind of machine (METHODOLOGY §3b). Pure.

A resource has one or more groups of nodes: the data nodes and the master nodes of a search domain,
for example. For each group the plan says which types it may run, and how many it needs of each. An
Auto Scaling group with a mixed instances policy, or an EKS node group with several types, runs one
of them or a mix, and only AWS decides which.

`text()` and `parse()` are one format for plan values in a result: `4*m5.large|4*m5a.large`, groups
joined by `+`, each with its role in front if it has one: `data:3*r5.large.search`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from itertools import product

from emissiongate.contracts import Projection
from emissiongate.core import projection as pj
from emissiongate.core import uncertainty
from emissiongate.core.factors import FactorNotFound, Factors
from emissiongate.core.prices import Prices

MAX_NODES = 1_000_000
MAX_OPTIONS = 100
_LABEL = r"[a-z0-9]+(?:-[a-z0-9]+)*"
# An EC2 type, alone or in the name a managed service gives its node.
NODE_TYPE = (
    rf"(?:(?:db|cache|ml|kafka|express)\.)?{_LABEL}\.{_LABEL}(?:\.(?:search|elasticsearch))?"
)
_OPTION = rf"(?:[0-9]{{1,12}}\*{NODE_TYPE})"
ROLE = "data|masters|warm|coordinators|v[a-z]"  # the last is a variant of a SageMaker endpoint
_GROUP = re.compile(rf"(?:(?P<role>{ROLE}):)?(?P<options>{_OPTION}(?:\|{_OPTION})*)")


@dataclass(frozen=True)
class Nodes:
    options: tuple[tuple[str, int], ...]  # (type, how many of it): it runs one of these, or a mix
    role: str = ""

    def times(self, n: int) -> Nodes:
        return replace(self, options=tuple((t, count * n) for t, count in self.options))

    @property
    def types(self) -> tuple[str, ...]:
        return tuple(t for t, _ in self.options)


@dataclass(frozen=True)
class Fleet:
    nodes: tuple[Nodes, ...]
    region: str
    hours_per_year: float = pj.HOURS_PER_YEAR


def text(nodes: tuple[Nodes, ...]) -> str:
    return "+".join(
        (f"{g.role}:" if g.role else "") + "|".join(f"{n}*{t}" for t, n in g.options) for g in nodes
    )


def parse(value: str) -> tuple[Nodes, ...] | None:
    """The groups `text` wrote, or None for anything else: a result can come from outside."""
    out = []
    for part in value.split("+") if len(value) <= 20_000 else [""]:
        m = _GROUP.fullmatch(part)
        if m is None:
            return None
        pairs = (o.split("*", 1) for o in m["options"].split("|"))
        out.append(Nodes(tuple((t, int(n)) for n, t in pairs), m["role"] or ""))
    return tuple(out)


Loads = tuple[float, float, float]  # lowest, central, highest


def assumed_loads(
    factors: Factors, before: tuple[Nodes, ...], after: tuple[Nodes, ...], gate: dict
) -> dict[str, Loads]:
    """CPU load of each group, by role, where nobody has measured one: the mean over its present
    types, for both sides; and the policy's band, wider when a type's own load is outside it."""
    out = {}
    for g in (*after, *before):  # the present side last, so it is the one that holds
        found = [pj.assumed_loads(factors, t, gate) for t in g.types]
        out[g.role] = (
            min(low for low, _, _ in found),
            sum(cpu for _, cpu, _ in found) / len(found),
            max(high for _, _, high in found),
        )
    return out


def _spread(before: Nodes | None, after: Nodes | None) -> list[tuple[int | None, int | None]]:
    """Which options can stand beside each other. A group that keeps its types, in any order, keeps
    the one it runs; with others it may run any of the new ones."""
    b = range(len(before.options)) if before else [None]
    a = range(len(after.options)) if after else [None]
    if before and after and sorted(before.types) == sorted(after.types):
        return [(n, after.types.index(t)) for n, t in enumerate(before.types)]
    return list(product(b, a))


def project(
    address: str,
    before: Fleet | None,
    after: Fleet | None,
    factors: Factors,
    gate: dict,
    prices: Prices | None = None,
) -> Projection:
    """A projection for groups of nodes that nobody has measured. Always assumed.

    The central value is the mean over each group's types. The range runs from the type that uses
    the least at the lowest load to the one that uses the most at the highest, and the range of the
    change is over every pair of types that can stand before and after.
    """
    try:
        cpu = assumed_loads(
            factors, before.nodes if before else (), after.nodes if after else (), gate
        )
        if not cpu:
            raise ValueError("no instance type")
        sums = {k: 0.0 for k in ("b", "b_lo", "b_hi", "a", "a_lo", "a_hi", "d_lo", "d_hi", "kwh")}
        provenance: dict = {}
        groups = []
        for role in sorted(cpu):
            low, central, high = cpu[role]
            loads = ((low, low), (central, float(gate["assumed_gpu_utilisation"])), (high, high))
            sides: list[Nodes | None] = []
            energies: list[list[tuple[pj.Energy, ...]]] = []
            for name, fleet in (("b", before), ("a", after)):
                g = next((g for g in fleet.nodes if g.role == role), None) if fleet else None
                sides.append(g)
                if g is None or fleet is None:
                    energies.append([])
                    continue
                found = [
                    tuple(
                        pj.energy_kg(
                            factors, pj.UnitState(t, n, fleet.region, fleet.hours_per_year), u, gpu
                        )
                        for u, gpu in loads
                    )
                    for t, n in g.options
                ]
                energies.append(found)
                sums[name] += sum(e[1].kg for e in found) / len(found)
                sums[f"{name}_lo"] += min(e[0].kg for e in found)
                sums[f"{name}_hi"] += max(e[2].kg for e in found)
                sign = 1 if name == "a" else -1
                sums["kwh"] += sign * sum(e[1].kwh for e in found) / len(found)
                if name == "a" or after is None:
                    provenance |= dict.fromkeys(p for e in found for p in e[1].provenance)
            groups.append(
                tuple(
                    [
                        uncertainty.Load(t, n, f.hours_per_year, *loads[1], 1 / len(g.options))
                        for t, n in g.options
                    ]
                    if g is not None and f is not None
                    else []
                    for g, f in zip(sides, (before, after), strict=True)
                )
            )
            deltas = [
                (energies[1][a][end].kg if a is not None else 0.0)
                - (energies[0][b][end].kg if b is not None else 0.0)
                for b, a in _spread(*sides)
                for end in range(3)  # the central one too: a CPU and a GPU load can pull apart
            ]
            sums["d_lo"] += min(deltas)
            sums["d_hi"] += max(deltas)
        regions = [f.region if f else None for f in (before, after)]
        f_lo, f_hi = uncertainty.around(
            sums["a"] - sums["b"], uncertainty.of_load(factors, groups, *regions)
        )
        provenance |= dict.fromkeys(uncertainty.sources(factors, *regions))
        return Projection(
            address=address,
            basis="assumed",
            kg_co2e_yr_before=sums["b"],
            kg_co2e_yr_after=sums["a"],
            kg_co2e_yr_before_low=sums["b_lo"],
            kg_co2e_yr_before_high=sums["b_hi"],
            kg_co2e_yr_after_low=sums["a_lo"],
            kg_co2e_yr_after_high=sums["a_hi"],
            kg_co2e_yr_delta_low=sums["d_lo"],
            kg_co2e_yr_delta_high=sums["d_hi"],
            kg_co2e_yr_factors_low=f_lo,
            kg_co2e_yr_factors_high=f_hi,
            kwh_yr_delta=sums["kwh"],
            usd_yr_delta=_usd(before, after, prices),
            provenance=list(provenance),
        )
    except (FactorNotFound, ValueError) as exc:
        return Projection(
            address=address,
            basis="assumed",
            kg_co2e_yr_before=0.0,
            kg_co2e_yr_after=0.0,
            kwh_yr_delta=0.0,
            usd_yr_delta=None,
            provenance=[],
            quantified=False,
            reason=str(exc),
        )


def _usd(before: Fleet | None, after: Fleet | None, prices: Prices | None) -> float | None:
    """Change in yearly cost at the mean price of each group's types, or None: unknown."""
    if before == after:
        return 0.0
    total = 0.0
    for sign, fleet in ((-1, before), (1, after)):
        for g in fleet.nodes if fleet else ():
            assert fleet is not None
            hourly = [prices.hour(fleet.region, t) if prices else None for t in g.types]
            if None in hourly:
                return None
            cost = [p * n for p, (_, n) in zip(hourly, g.options, strict=True) if p is not None]
            total += sign * sum(cost) / len(cost) * fleet.hours_per_year
    return total
