"""Diff Collector (gate): pair two sides by address; extract carbon-relevant attributes.

GATE §3: launch template + ASG (instance_type, desired_capacity, region), autoscaling schedules
(hours on, and the size while on), aws_instance, aws_db_instance, aws_ebs_volume, in every module.
Everything else is listed as not assessed, and so are changes that do not move carbon, such as tags.
`core/planjson.py` reads the plans; an attribute it does not know is `missing`, never defaulted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any

from emissiongate.contracts import ResourceChange
from emissiongate.core import planjson
from emissiongate.core.projection import hours_per_year

STORAGE_TYPES = ("aws_ebs_volume",)
MAX_COUNT = 1_000_000


@dataclass(frozen=True)
class Unit:
    address: str
    tf_type: str
    name: str
    region: str | None
    group: str  # the address without the resource's own count or for_each key
    module: str = ""
    instance_type: str | None = None
    count: int = 1
    hours_per_year: float = 8760.0
    schedules: tuple[tuple[str, str, int], ...] = ()
    tags: dict[str, str] = field(default_factory=dict)
    unclear_tags: frozenset[str] = frozenset()  # tags whose value the plan does not say; "*": any
    storage_gb: float | None = None
    storage_type: str | None = None
    missing: tuple[str, ...] = ()  # attributes the plan did not resolve: never defaulted
    raw: tuple = field(default=(), repr=False)  # all the plan says about it, only ever compared
    instances: tuple[Unit, ...] = field(default=(), repr=False, compare=False)  # that it stands for
    parts: tuple[tuple[str, str], ...] = ()  # (module, `type.name`) its figure is read from
    first_version: bool = False  # its type is right only if the group is new (planjson.FIRST)

    @property
    def in_root(self) -> bool:
        """One resource of the root module: its name alone says which one it is."""
        return not self.module and self.address == self.group

    def attrs(self) -> dict[str, str]:
        out = {"region": self.region or "unknown"}
        if self.tf_type not in STORAGE_TYPES:
            out |= {
                "instance_type": self.instance_type or "unknown",
                "count": str(self.count),
                "hours_per_year": f"{self.hours_per_year:.1f}",
            }
        if self.storage_gb is not None:
            out |= {
                "size_gb": f"{self.storage_gb:g}",
                "type": self.storage_type or "?",
                "count": str(self.count),
            }
        return out


@dataclass
class PlanView:
    units: dict[str, Unit]  # by address, one per resource instance
    other: dict[str, dict[str, dict]] = field(repr=False)  # group -> address -> values
    config: planjson.Config | None = field(default=None, repr=False)
    used: set[str] = field(default_factory=set)  # addresses of templates and schedules in a unit


@dataclass
class Comparison:
    before: dict[str, Unit]
    after: dict[str, Unit]
    changes: list[ResourceChange]
    config: planjson.Config | None = field(default=None, repr=False)  # the pull request's


def _tags(values: dict) -> dict[str, str]:
    if isinstance(values.get("tag"), list):
        pairs = [(t.get("key"), t.get("value")) for t in values["tag"] if isinstance(t, dict)]
    else:
        tags = values.get("tags")
        pairs = list(tags.items()) if isinstance(tags, dict) else []
    return {str(k): str(v) for k, v in pairs if k is not None and v is not None}


def _unclear_tags(values: dict, raw: dict) -> frozenset[str]:
    """Tags whose value is unknown or sensitive. `raw` still has what `values` hides."""
    if "tag" in values or "tag" in raw:
        tags = values.get("tag")
        if not isinstance(tags, list):
            return frozenset("*")
        pairs = [
            (t.get("key"), t.get("value")) if isinstance(t, dict) else (None,) * 2 for t in tags
        ]
    else:
        tags = values.get("tags")
        if "tags" not in values or (tags is None and raw.get("tags") is not None):
            return frozenset("*")
        pairs = list(tags.items()) if isinstance(tags, dict) else []
    return frozenset("*" if k is None else str(k) for k, v in pairs if k is None or v is None)


def _number(value: Any, whole: bool = True) -> float | None:
    """A finite number from 0 to a sane maximum, else None (unknown)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not 0 <= value <= MAX_COUNT or not math.isfinite(value):
        return None
    return None if whole and value != int(value) else value


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


SIZES = ("desired_capacity", "min_size", "max_size")


def _within_bounds(values: dict, gaps: list[str]) -> int | None:
    """The size an Auto Scaling group runs at. AWS keeps it within the minimum and the maximum, also
    when only a bound changes; in real state `desired_capacity` is then still the old one."""
    sizes = [_number(values.get(k)) for k in SIZES]
    gaps += [k for k, x in zip(SIZES, sizes, strict=True) if x is None]
    desired, low, high = sizes
    if desired is None or low is None or high is None:
        return None
    return int(min(max(desired, low), high))


STANDBY = "Multi-AZ standby"  # known, but not in the figures


def _standby(db: planjson.Instance, side: planjson.Side) -> list[str]:
    """What is missing about a database's standby. There is none unless the configuration asks."""
    if isinstance(db.values.get("multi_az"), bool):
        return [STANDBY] if db.values["multi_az"] else []
    if "multi_az" not in db.values and side.config and side.config.omits(db, "multi_az"):
        return []
    return ["whether it has a Multi-AZ standby"]


def _written(i: planjson.Instance, name: str, side: planjson.Side) -> bool:
    return side.config is not None and side.config.expression(i, name) is not None


def _scheduled(
    group: planjson.Instance, actions: list[planjson.Instance], side: planjson.Side
) -> tuple[tuple[tuple[str, str, int], ...], int | None, float]:
    """(schedules, size while on, hours per year); ValueError unless none, or one on and one off.

    While a schedule applies, its size is the group's size. The desired capacity in real state is
    only what it happened to be when the plan ran: 0 at night. A size outside the bounds that then
    hold is not what the group would run at, so it is not known.
    """
    bounds = [[a.values.get(k) for a in actions] for k in ("min_size", "max_size")]
    for n, key in enumerate(("min_size", "max_size")):
        if all(x == -1 for x in bounds[n]):  # no action changes this one, so the group's own holds
            bounds[n] = [group.values.get(key)] * len(actions)
    found = []
    for a, low, high in zip(actions, *bounds, strict=True):
        size, low, high = (_number(x) for x in (a.values.get("desired_capacity"), low, high))
        if size is None or low is None or high is None or not low <= size <= high:
            raise ValueError("the scheduled size is not known")
        ends = a.values.get("end_time")
        if ends or ("end_time" not in a.values and _written(a, "end_time", side)):
            raise ValueError("the schedule ends")
        found.append((str(a.values.get("recurrence")), str(a.values.get("time_zone")), int(size)))
    schedules = tuple(sorted(found))
    if len({s[1] for s in schedules}) > 1:
        raise ValueError("the times are in different time zones")
    hours = hours_per_year(list(schedules))
    return schedules, max((s[2] for s in schedules), default=None), hours


def view(side: planjson.Side) -> PlanView:
    units: dict[str, Unit] = {}
    other: dict[str, dict[str, dict]] = {}
    used: set[str] = set()
    actions, unclear = planjson.schedules(side)
    for i in side.instances:
        v = i.values
        gaps: list[str] = [i.problem] if i.problem else []
        unit = Unit(
            i.address,
            i.type,
            i.name,
            planjson.region(i, side),
            i.group,
            i.module,
            tags=_tags(v),
            unclear_tags=_unclear_tags(v, i.raw),
            raw=(i.raw,),
            parts=((i.module, i.short),),
        )
        if i.type == "aws_autoscaling_group":
            template, unknown = planjson.launch_template(i, side)
            itype = _text(template.values.get("instance_type")) if template else None
            gaps += [(None if template else unknown) or "instance_type"] if itype is None else []
            used |= {template.address} if template and itype else set()
            desired = _within_bounds(v, gaps)
            applied = actions.get(i.address, [])
            schedules, size, hours = (), None, 8760.0
            try:
                if i.address in unclear:
                    raise ValueError("a schedule may apply")
                schedules, size, hours = _scheduled(i, applied, side)
                used |= {s.address for s in applied}
            except ValueError:
                gaps.append("schedule")
            if size is not None:  # a schedule sets the size, whatever the group says
                gaps = [g for g in gaps if g not in SIZES]
            unit = replace(
                unit,
                instance_type=itype,
                count=int(size if size is not None else desired or 0),
                hours_per_year=hours,
                schedules=schedules,
                raw=(i.raw, template.raw if template else None, *(s.raw for s in applied)),
                parts=tuple((x.module, x.short) for x in (i, template, *applied) if x is not None),
                first_version=unknown == planjson.FIRST,
            )
        elif i.type in ("aws_instance", "aws_db_instance"):
            key = "instance_type" if i.type == "aws_instance" else "instance_class"
            unit = replace(unit, instance_type=_text(v.get(key)))
            gaps += [] if unit.instance_type else ["instance_type"]
            gaps += _standby(i, side) if i.type == "aws_db_instance" else []
        elif i.type in STORAGE_TYPES:
            size_gb, storage_type = _number(v.get("size"), whole=False), _text(v.get("type"))
            unit = replace(
                unit,
                storage_gb=None if size_gb is None else float(size_gb),
                storage_type=storage_type,
            )
            gaps += [k for k, x in (("size", size_gb), ("type", storage_type)) if x is None]
        else:
            other.setdefault(i.group, {})[i.address] = i.raw
            continue
        units[i.address] = replace(unit, missing=tuple(gaps))
    return PlanView(units, other, side.config, used)


def _alike(units: list[Unit]) -> bool:
    """Whether the instances of a resource differ in nothing but their key and name tag."""
    return all((u.attrs(), u.missing) == (units[0].attrs(), units[0].missing) for u in units)


def _rows(base: PlanView, head: PlanView) -> tuple[dict[str, Unit], dict[str, Unit]]:
    """One unit per resource, with its count, where all its instances are alike on both sides;
    otherwise one unit per instance."""
    out: tuple[dict[str, Unit], dict[str, Unit]] = ({}, {})
    groups: dict[str, tuple[list[Unit], list[Unit]]] = {}
    for n, side in enumerate((base, head)):
        for u in side.units.values():
            groups.setdefault(u.group, ([], []))[n].append(u)
    for group, sides in groups.items():
        together = all(_alike(units) for units in sides)
        for rows, units in zip(out, sides, strict=True):
            if together and units:
                total = sum(u.count for u in units)
                raw = tuple(u.raw for u in units)
                rows[group] = replace(
                    units[0], address=group, count=total, raw=raw, instances=tuple(units)
                )
            elif units:
                rows.update({u.address: u for u in units})
    return out


def _untagged(raw: Any) -> Any:
    """`Unit.raw` without the resource's tags, which never change a figure."""
    if isinstance(raw, tuple):
        return tuple(_untagged(r) for r in raw)
    if isinstance(raw, dict):
        return {k: v for k, v in raw.items() if k not in ("tag", "tags", "tags_all")}
    return raw


def compare(base: PlanView, head: PlanView) -> Comparison:
    before, after = _rows(base, head)
    changes: list[ResourceChange] = []
    for addr in sorted(set(before) | set(after)):
        b, h = before.get(addr), after.get(addr)
        if b and h and b.instance_type != h.instance_type and (b.first_version or h.first_version):
            h = after[addr] = replace(h, missing=(*h.missing, "launch template version"))
        if b is None:
            changes.append(
                ResourceChange(address=addr, change="added", carbon_relevant=True, after=h.attrs())  # type: ignore[union-attr]
            )
        elif h is None:
            changes.append(
                ResourceChange(
                    address=addr, change="removed", carbon_relevant=True, before=b.attrs()
                )
            )
        else:
            # Something not known on both sides may still have changed: list it, never drop it.
            unread = bool({*b.missing, *h.missing} - {STANDBY}) and (
                _untagged(b.raw) != _untagged(h.raw)
            )
            relevant = b.attrs() != h.attrs() or b.missing != h.missing or unread
            changes.append(
                ResourceChange(
                    address=addr,
                    change="changed" if relevant or b.raw != h.raw else "unchanged",
                    carbon_relevant=relevant,
                    before=b.attrs(),
                    after=h.attrs(),
                )
            )
    # A launch template or schedule that a unit above accounts for is not listed again.
    used = base.used | head.used
    for group in sorted(set(base.other) | set(head.other)):
        old, new = (
            {a: v for a, v in side.other.get(group, {}).items() if a not in used}
            for side in (base, head)
        )
        if old != new:
            kind = "added" if not old else ("removed" if not new else "changed")
            changes.append(ResourceChange(address=group, change=kind, carbon_relevant=False))
    return Comparison(before, after, changes, head.config)
