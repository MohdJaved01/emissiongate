"""Projections for proposed changes (METHODOLOGY §3b, GATE §4). Pure functions.

- existing resource with telemetry, unchanged shape: observed utilisation
- capacity change: u_new = min(1, u_old × count_old / count_new)   (total work held constant; a
  standby is no capacity)
- instance type change: u_new = min(1, u_old × vcpu_old / vcpu_new)
- new resource without telemetry: CPU at CCF's default (0.50), or a burstable type's baseline; GPU
  at the policy's assumed value. Published as a central value plus the policy band (default
  0.10–0.90, wider where the baseline is outside it): label `assumed`
- existing resource without telemetry: the same, with the load of its present type on both sides
- removed resource: its current energy becomes a negative delta
Hours come from autoscaling-schedule recurrences (24×7 when none). Totals use the annual tier.
"""

from __future__ import annotations

from dataclasses import dataclass

from emissiongate.contracts import Projection, Provenance
from emissiongate.core import energy, uncertainty
from emissiongate.core.factors import FactorNotFound, Factors

HOURS_PER_YEAR = 8760.0
HOURS_PER_WEEK = 168.0
DAY_NAMES = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


@dataclass(frozen=True)
class UnitState:
    instance_type: str
    count: int
    region: str
    hours_per_year: float  # per instance
    copies: int = 1  # a standby is a copy with the same load, so it takes no work from the others


@dataclass(frozen=True)
class Observed:
    u_cpu: float
    u_gpu: float | None
    p95_cpu: float | None


@dataclass(frozen=True)
class Energy:
    kwh: float
    kg: float
    provenance: tuple[Provenance, ...]


def _day(token: str) -> int:
    """Cron day of week: MON..SUN or 0..7 (0 and 7 are Sunday). Anything else raises ValueError."""
    if token.upper() in DAY_NAMES:
        return DAY_NAMES.index(token.upper())
    if token.isdigit() and 0 <= int(token) <= 7:
        return (int(token) - 1) % 7
    raise ValueError(f"unsupported cron day-of-week {token!r}")


def _days(spec: str) -> set[int]:
    """Days of the week in a cron field, Monday = 0."""
    if spec in ("*", "?", "0-7"):  # 0 and 7 are both Sunday, so this one names every day
        return set(range(7))
    days: set[int] = set()
    for part in spec.split(","):
        if "-" in part:
            a, b = (_day(x) for x in part.split("-", 1))
            days.update(range(a, b + 1) if a <= b else [*range(a, 7), *range(0, b + 1)])
        else:
            days.add(_day(part))
    return days


def _week(recurrence: str) -> list[int]:
    """Minutes of the week, from Monday 00:00, at which a weekly recurrence fires."""
    fields = recurrence.split()
    if len(fields) != 5 or not (fields[0].isdigit() and fields[1].isdigit()):
        raise ValueError(f"unsupported recurrence {recurrence!r}")
    minute, hour = int(fields[0]), int(fields[1])
    if minute > 59 or hour > 23 or any(f not in ("*", "?") for f in fields[2:4]):
        raise ValueError(f"unsupported recurrence {recurrence!r}")
    return [day * 1440 + hour * 60 + minute for day in _days(fields[4])]


def weekly_size(schedules: list[tuple[str, str, int]]) -> tuple[int, float]:
    """(largest size, hours per year) of a group whose weekly schedules set its size: that many
    instances for that long are all its instance hours. ValueError if the week is not known."""
    if not schedules:
        raise ValueError("no schedules")
    sizes: dict[int, int] = {}
    for recurrence, _, size in schedules:
        for at in _week(recurrence):
            if sizes.setdefault(at, size) != size:
                raise ValueError("two sizes at the same time")
    largest = max(sizes.values())
    if not largest:
        return 0, HOURS_PER_YEAR
    times = sorted(sizes)
    week = 7 * 1440
    minutes = sum(
        ((following - start) % week or week) * sizes[start]  # one time in the week: all of it
        for start, following in zip(times, times[1:] + times[:1], strict=True)
    )
    return largest, minutes / largest / 60.0 * HOURS_PER_YEAR / HOURS_PER_WEEK


def hours_per_year(schedules: list[tuple[str, str, int]]) -> float:
    """Instance hours per year from (recurrence, time_zone, desired_capacity) pairs; none = 24×7.

    One recurrence switches on and one off, each weekly. Anything else raises ValueError.
    """
    if not schedules:
        return HOURS_PER_YEAR
    ups = [s for s in schedules if s[2] > 0]
    downs = [s for s in schedules if s[2] == 0]
    if len(ups) != 1 or len(downs) != 1:
        raise ValueError("not one on time and one off time")
    on, off = set(_week(ups[0][0])), set(_week(downs[0][0]))
    if on & off:
        raise ValueError("switched on and off at the same time")
    times = sorted(on | off)
    week = 7 * 1440
    minutes = sum(
        (following - start) % week
        for start, following in zip(times, times[1:] + times[:1], strict=True)
        if start in on
    )
    return minutes / 60.0 * HOURS_PER_YEAR / HOURS_PER_WEEK


def energy_kg(
    factors: Factors, state: UnitState, u_cpu: float, u_gpu: float | None = None
) -> Energy:
    spec = factors.instance(state.instance_type).value
    gpu = (u_gpu if u_gpu is not None else u_cpu) if spec.gpu_count else None
    e = energy.compute(
        factors, state.instance_type, u_cpu, gpu, hours=state.hours_per_year, count=state.count
    )
    intensity = factors.region_g_per_kwh(state.region)
    return Energy(
        e.kwh, energy.kg_co2e(e.kwh, intensity.value), (*e.provenance, intensity.provenance)
    )


def projected_u(before: UnitState | None, after: UnitState, obs: Observed) -> float:
    u = obs.u_cpu
    if before is None:
        return u
    if before.count != after.count and after.count > 0:
        u = min(1.0, u * before.count / after.count)
    if before.instance_type != after.instance_type:
        return u  # applied by the caller with factors (vCPU ratio)
    return u


def factor_range(
    factors: Factors,
    before: tuple[UnitState, float, float | None] | None,
    after: tuple[UnitState, float, float | None] | None,
) -> uncertainty.Range:
    """How far the change moves with the other published values. Each side is a state with its CPU
    and GPU load."""

    def load(side: tuple[UnitState, float, float | None] | None) -> list[uncertainty.Load]:
        if side is None:
            return []
        state, u_cpu, u_gpu = side
        gpu = u_gpu if u_gpu is not None else u_cpu
        return [
            uncertainty.Load(state.instance_type, state.count, state.hours_per_year, u_cpu, gpu)
        ]

    kg = [energy_kg(factors, *side).kg if side else 0.0 for side in (before, after)]
    regions = [side[0].region if side else None for side in (before, after)]
    return uncertainty.around(
        kg[1] - kg[0], uncertainty.of_load(factors, [(load(before), load(after))], *regions)
    )


def _sources(factors: Factors, *states: UnitState | None) -> tuple[Provenance, ...]:
    return uncertainty.sources(factors, *(s.region if s else None for s in states))


def _type_ratio(factors: Factors, before: UnitState, after: UnitState) -> float:
    if before.instance_type == after.instance_type:
        return 1.0
    return (
        factors.instance(before.instance_type).value.vcpu
        / factors.instance(after.instance_type).value.vcpu
    )


def assumed_loads(factors: Factors, instance_type: str, gate: dict) -> tuple[float, float, float]:
    """(lowest, central, highest) CPU load of a type nobody has measured. The policy's band is made
    wider when a burstable type's baseline is outside it."""
    low, high = (float(x) for x in gate["assumed_utilisation_band"])
    cpu = factors.assumed_cpu(instance_type).value
    return min(low, cpu), cpu, max(high, cpu)


def _assumed(
    factors: Factors, state: UnitState | None, loads: tuple[float, float, float], gate: dict
) -> tuple[Energy | None, Energy | None, Energy | None]:
    """(central, lowest, highest) energy of a resource nobody has measured."""
    if state is None:
        return None, None, None
    low, cpu, high = loads
    return (
        energy_kg(factors, state, cpu, float(gate["assumed_gpu_utilisation"])),
        energy_kg(factors, state, low, low),
        energy_kg(factors, state, high, high),
    )


def project(
    address: str,
    before: UnitState | None,
    after: UnitState | None,
    observed: Observed | None,
    factors: Factors,
    gate: dict,
    usd_per_hour: dict[str, float] | None = None,
) -> Projection:
    try:
        if before is None and after is None:
            raise ValueError("nothing to project")
        if observed is None:
            # One load for both sides. A load for each type would show the change of assumption as
            # if it were a change of the machine.
            present = before or after
            loads = assumed_loads(factors, present.instance_type, gate)  # type: ignore[union-attr]
            b, b_lo, b_hi = _assumed(factors, before, loads, gate)
            a, lo, hi = _assumed(factors, after, loads, gate)
            prov = (a or b).provenance  # type: ignore[union-attr]
            gpu = float(gate["assumed_gpu_utilisation"])
            f_lo, f_hi = factor_range(
                factors,
                (before, loads[1], gpu) if before else None,
                (after, loads[1], gpu) if after else None,
            )
            return Projection(
                address=address,
                basis="assumed",
                kg_co2e_yr_before=b.kg if b else 0.0,
                kg_co2e_yr_after=a.kg if a else 0.0,
                kg_co2e_yr_after_low=lo.kg if lo else 0.0,
                kg_co2e_yr_after_high=hi.kg if hi else 0.0,
                kg_co2e_yr_before_low=b_lo.kg if b_lo else 0.0,
                kg_co2e_yr_before_high=b_hi.kg if b_hi else 0.0,
                kg_co2e_yr_factors_low=f_lo,
                kg_co2e_yr_factors_high=f_hi,
                kwh_yr_delta=(a.kwh if a else 0.0) - (b.kwh if b else 0.0),
                usd_synthetic_yr_delta=_usd(before, after, usd_per_hour),
                provenance=list(dict.fromkeys((*prov, *_sources(factors, before, after)))),
            )
        b = energy_kg(factors, before, observed.u_cpu, observed.u_gpu) if before else None
        a = None
        u = observed.u_cpu
        if after is not None:
            if before is not None:
                if after.count > 0:
                    share = (before.count / before.copies) / (after.count / after.copies)
                    u = min(1.0, u * share)
                u = min(1.0, u * _type_ratio(factors, before, after))
            a = energy_kg(factors, after, u, observed.u_gpu)
        shape_changed = (
            before is not None
            and after is not None
            and (before.count != after.count or before.instance_type != after.instance_type)
        )
        prov = (a or b).provenance  # type: ignore[union-attr]
        f_lo, f_hi = factor_range(
            factors,
            (before, observed.u_cpu, observed.u_gpu) if before else None,
            (after, u, observed.u_gpu) if after else None,
        )
        return Projection(
            address=address,
            basis="observed_projected" if shape_changed else "observed",
            kg_co2e_yr_before=b.kg if b else 0.0,
            kg_co2e_yr_after=a.kg if a else 0.0,
            kg_co2e_yr_factors_low=f_lo,
            kg_co2e_yr_factors_high=f_hi,
            kwh_yr_delta=(a.kwh if a else 0.0) - (b.kwh if b else 0.0),
            usd_synthetic_yr_delta=_usd(before, after, usd_per_hour),
            provenance=list(dict.fromkeys((*prov, *_sources(factors, before, after)))),
        )
    except (FactorNotFound, ValueError) as exc:
        return Projection(
            address=address,
            basis="assumed" if observed is None else "observed",
            kg_co2e_yr_before=0.0,
            kg_co2e_yr_after=0.0,
            kwh_yr_delta=0.0,
            usd_synthetic_yr_delta=None,
            provenance=[],
            quantified=False,
            reason=str(exc),
        )


def _usd(
    before: UnitState | None, after: UnitState | None, prices: dict[str, float] | None
) -> float | None:
    """Change in yearly cost, or None when a price is missing: unknown, never zero, and never a
    reason to withhold the carbon figure (METHODOLOGY §3b)."""
    if before == after:
        return 0.0
    total = 0.0
    for sign, state in ((-1, before), (1, after)):
        if state is None:
            continue
        price = (prices or {}).get(state.instance_type)
        if price is None:
            return None
        total += sign * price * state.count * state.hours_per_year
    return total
