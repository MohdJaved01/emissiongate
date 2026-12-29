"""Diff Collector (gate): pair two sides by address; extract carbon-relevant attributes.

GATE §3: what a resource runs (`core/runs.py`: groups, servers, databases, containers, caches), its
region and its hours, and EBS volumes, in every module. Everything else is listed as not assessed,
and so are changes that do not move carbon, such as tags. `core/planjson.py` reads the plans; an
attribute it does not know is `missing`, never defaulted.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from emissiongate.contracts import ResourceChange
from emissiongate.core import fleet, locate, planjson, runs

STORAGE_TYPES = ("aws_ebs_volume",)


TagSet = tuple[dict[str, str], frozenset[str]]  # tags, and the keys of those that are not clear
UNCLEAR: TagSet = ({}, frozenset("*"))
MAX_TAG_SETS = 10_000  # a pull request chooses how many there are; more are not clear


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
    nodes: tuple[fleet.Nodes, ...] = ()  # what it runs, if not just `count` of `instance_type`
    role: str = ""  # of those `count`, if there could be other groups beside them
    copies: int = 1  # of which this many do the same work (projection.UnitState)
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
    # Addresses of the launch templates of an Auto Scaling group; None: one of them is not known.
    templates: tuple[str, ...] | None = field(default=(), compare=False)
    first_version: bool = False  # its type is right only if the group is new (planjson.FIRST)

    @property
    def in_root(self) -> bool:
        """One resource of the root module: its name alone says which one it is."""
        return not self.module and self.address == self.group

    @property
    def several_sizes(self) -> bool:
        """Its schedules give it more than one size while it is on. A measured load is then of a
        size nobody knows, so it is not used."""
        return len({size for _, _, size in self.schedules if size}) > 1

    def attrs(self) -> dict[str, str]:
        out = {"region": self.region or "unknown"}
        if self.nodes:
            out |= {
                "nodes": fleet.text(self.nodes),
                "hours_per_year": f"{self.hours_per_year:.1f}",
            }
        elif self.tf_type not in STORAGE_TYPES:
            out |= {
                "instance_type": self.instance_type or "unknown",
                "count": str(self.count),
                "hours_per_year": f"{self.hours_per_year:.1f}",
            }
        if self.several_sizes:
            out["sizes"] = "several"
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
    elsewhere: set[str] = field(default_factory=set)  # addresses that run on instances of others
    # by launch template: its tags, and those it gives to what it starts, each with the unclear ones
    template_tags: dict[str, list[TagSet]] = field(default_factory=dict)

    def tags_of(self, unit: Unit) -> list[TagSet]:
        """Every set of tags a guardrail must allow: of each instance the unit stands for, alone and
        with those of each launch template it starts from, which protect what it runs too."""
        units = unit.instances or (unit,)
        own = _distinct([(u.tags, u.unclear_tags) for u in units])
        names = {x for u in units for x in (("",) if u.templates is None else u.templates)}
        given = _distinct(
            [t for x in sorted(names) for t in self.template_tags.get(x) or [UNCLEAR]]
        )
        if len(own) * len(given) > MAX_TAG_SETS:
            return [UNCLEAR]
        return own + [(a | b, x | y) for a, x in own for b, y in given]


@dataclass
class Comparison:
    before: dict[str, Unit]
    after: dict[str, Unit]
    changes: list[ResourceChange]
    config: planjson.Config | None = field(default=None, repr=False)  # the pull request's


def environments(*sides: Unit | None) -> dict[str, list[str] | bool]:
    """The `Environment` tags of a resource, before and after, and whether each instance has one
    that can be read. For the rules of an environment (core/approval.py)."""
    units = [i for u in sides if u is not None for i in (u.instances or (u,))]
    values, known = set(), bool(units)
    for u in units:
        value = u.tags.get("Environment", "").strip()
        if not value or u.unclear_tags & {"*", "Environment"}:
            known = False
        else:
            values.add(value)
    return {"environments": sorted(values), "environments_known": known}


def _distinct(found: list[TagSet]) -> list[TagSet]:
    """Without repetition: the instances of a large `count` usually have the same tags."""
    return list({(frozenset(t.items()), unclear): (t, unclear) for t, unclear in found}.values())


def _tags(values: dict) -> dict[str, str]:
    if isinstance(values.get("tag"), list):
        pairs = [(t.get("key"), t.get("value")) for t in values["tag"] if isinstance(t, dict)]
    else:  # `tags_all` has the provider's `default_tags` too
        maps = [values.get("tags_all"), values.get("tags")]
        pairs = [pair for m in maps if isinstance(m, dict) for pair in m.items()]
    return {str(k): str(v) for k, v in pairs if k is not None and v is not None}


def _unclear_tags(values: dict, raw: dict, unknown: dict, defaults: bool) -> frozenset[str]:
    """Tags whose value is unknown or sensitive. `raw` still has what `values` hides. A resource
    without tags always has an unknown `tags_all`: it says something only if a provider has
    `defaults`."""
    if "tag" in values or "tag" in raw:
        tags = values.get("tag")
        if not isinstance(tags, list):
            return frozenset("*")
        pairs = [
            (t.get("key"), t.get("value")) if isinstance(t, dict) else (None,) * 2 for t in tags
        ]
    else:
        if "tags" not in values:
            return frozenset("*")
        pairs = []
        for key in ("tags", "tags_all"):
            tags, later = values.get(key), unknown.get(key)
            if (later is True and (key == "tags" or defaults)) or (
                tags is None and raw.get(key) is not None
            ):
                return frozenset("*")
            pairs += list(tags.items()) if isinstance(tags, dict) else []
            pairs += [(k, None) for k, v in later.items() if v] if isinstance(later, dict) else []
    return frozenset("*" if k is None else str(k) for k, v in pairs if k is None or v is None)


def tags_of(i: planjson.Instance, defaults: bool) -> TagSet:
    """The tags whose value is clear, and the keys of the others. A sensitive one in `tags` is in
    `tags_all` too, where the plan does not mark it, so it is taken out of what is known."""
    unclear = _unclear_tags(i.values, i.raw, i.unknown, defaults)
    if any(i.values.get(k) is None and i.raw.get(k) is not None for k in ("tags", "tags_all")):
        return {}, unclear  # all of them are sensitive
    return {k: v for k, v in _tags(i.values).items() if k not in unclear}, unclear


def _template_tags(i: planjson.Instance, defaults: bool) -> list[TagSet]:
    """The tags of a launch template, and those it gives to what it starts."""
    key = "tag_specifications"
    out = [tags_of(i, defaults)]
    given, raw, later = i.values.get(key), i.raw.get(key), i.unknown.get(key)
    if given is None and raw is None and key in i.values:
        return out
    if not isinstance(given, list) or not all(isinstance(x, dict) for x in [*given, *(raw or [])]):
        return [*out, UNCLEAR]
    if not isinstance(later, list) or len(later) != len(given):
        later = [{}] * len(given)
    return out + [
        (_tags(x), _unclear_tags(x, r, u if isinstance(u, dict) else {}, False))
        for x, r, u in zip(given, raw, later, strict=True)
    ]


def view(side: planjson.Side) -> PlanView:
    units: dict[str, Unit] = {}
    other: dict[str, dict[str, dict]] = {}
    used: set[str] = set()
    elsewhere: set[str] = set()
    template_tags: dict[str, list[TagSet]] = {}
    defaults = side.config is None or side.config.default_tags
    for i in side.instances:
        v = i.values
        if i.type == locate.TEMPLATE:
            template_tags.setdefault(i.group, []).extend(_template_tags(i, defaults))
        gaps: list[str] = [i.problem] if i.problem else []
        known, unclear = tags_of(i, defaults)
        unit = Unit(
            i.address,
            i.type,
            i.name,
            planjson.region(i, side),
            i.group,
            i.module,
            tags=known,
            unclear_tags=unclear,
            raw=(i.raw,),
            parts=((i.module, i.short),),
        )
        if i.type == "aws_autoscaling_group":
            started = planjson.templates_of(i, side)
            names = None if started is None else tuple(sorted({t.group for t in started}))
            unit = replace(unit, templates=names)
        found = runs.read(i, side)
        if found and found.gaps == [runs.ELSEWHERE]:
            elsewhere.add(i.address)
            found = None
        if found:
            gaps += found.gaps
            used |= {r.address for r in found.read}
            only = found.nodes[0] if len(found.nodes) == 1 else None
            simple = only.options[0] if only and len(only.options) == 1 else None
            unit = replace(
                unit,
                instance_type=simple[0] if simple else None,
                count=simple[1] if simple else 0,
                nodes=() if simple else found.nodes,
                role=only.role if only else "",
                copies=found.copies,
                hours_per_year=found.hours_per_year,
                schedules=found.schedules,
                raw=(i.raw, *(r.raw for r in found.read)),
                parts=tuple((x.module, x.short) for x in (i, *found.read)),
                first_version=found.first_version,
            )
        elif i.type in STORAGE_TYPES:
            size_gb, storage_type = (
                runs.number(v.get("size"), whole=False),
                runs.text(v.get("type")),
            )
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
    return PlanView(units, other, side.config, used, elsewhere, template_tags)


def _alike(units: list[Unit]) -> bool:
    """Whether the instances of a resource differ in nothing but their key and name tag."""
    return all((u.attrs(), u.missing) == (units[0].attrs(), units[0].missing) for u in units)


def _moved(units: dict[str, Unit], other: PlanView) -> dict[str, Unit]:
    """`other`'s units, and those of `units` that run elsewhere there. An ECS service that moves
    between Fargate and EC2 still runs: on EC2 it adds to the load of instances that are counted
    themselves, by nobody knows how much."""
    gone = {a: u for a, u in units.items() if a in other.elsewhere}
    return other.units | {a: replace(u, missing=(runs.ELSEWHERE,)) for a, u in gone.items()}


def _rows(
    before: dict[str, Unit], after: dict[str, Unit]
) -> tuple[dict[str, Unit], dict[str, Unit]]:
    """One unit per resource, with its count, where all its instances are alike on both sides;
    otherwise one unit per instance."""
    out: tuple[dict[str, Unit], dict[str, Unit]] = ({}, {})
    groups: dict[str, tuple[list[Unit], list[Unit]]] = {}
    for n, side in enumerate((before, after)):
        for u in side.values():
            groups.setdefault(u.group, ([], []))[n].append(u)
    for group, sides in groups.items():
        together = all(_alike(units) for units in sides)
        for rows, units in zip(out, sides, strict=True):
            if together and units:
                total = sum(u.count for u in units)
                raw = tuple(u.raw for u in units)
                nodes = tuple(g.times(len(units)) for g in units[0].nodes)
                rows[group] = replace(
                    units[0],
                    address=group,
                    count=total,
                    nodes=nodes,
                    raw=raw,
                    instances=tuple(units),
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
    units = _moved(head.units, base), _moved(base.units, head)
    before, after = _rows(*units)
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
            unread = bool(b.missing or h.missing) and _untagged(b.raw) != _untagged(h.raw)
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
    used = base.used | head.used | set(units[0]) | set(units[1])
    for group in sorted(set(base.other) | set(head.other)):
        old, new = (
            {a: v for a, v in side.other.get(group, {}).items() if a not in used}
            for side in (base, head)
        )
        if old == new:
            continue
        rows = [(group, old, new)]
        if group in before or group in after:  # other instances of it have a row of that name
            each = sorted(a for a in old.keys() | new.keys() if old.get(a) != new.get(a))
            rows = [(a, old.get(a), new.get(a)) for a in each]
        for address, was, now in rows:
            kind = "added" if not was else ("removed" if not now else "changed")
            changes.append(ResourceChange(address=address, change=kind, carbon_relevant=False))
    return Comparison(before, after, changes, head.config)


def only_change(before: PlanView, after: PlanView, address: str) -> Unit | None:
    """The resource as it is after an edit; None if the edit did not change its figure, or changed
    that of another resource too."""
    found = compare(before, after)
    moved = [ch.address for ch in found.changes if ch.carbon_relevant and ch.change != "unchanged"]
    return found.after.get(address) if moved == [address] else None
