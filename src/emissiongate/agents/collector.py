"""Collector: a plan, the metrics and the code -> ResourceFacts (ADR-0067); read-only.

The plan says what runs, as in the gate and with its reader. The metrics say how much and how busy,
and the code where a resource is written. Whatever is not certain is listed with its reason, and has
no figure and no fix.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from emissiongate.agents import diff_collector
from emissiongate.agents.context import RunContext
from emissiongate.agents.diff_collector import TagSet, Unit
from emissiongate.contracts import Resource, ResourceKind
from emissiongate.core import hcl, locate, planjson, telemetry
from emissiongate.core.interventions import ResourceFacts
from emissiongate.core.regions import REGION_TIME_ZONES
from emissiongate.core.utilisation import summarise
from emissiongate.tools import metrics

log = logging.getLogger(__name__)
HOURS_PER_YEAR, WEEK = 8760.0, 168
GB_PER_TB = 1000.0  # decimal, as in METHODOLOGY G4 (500 GB = 0.5 TB)
SCHEDULE = "aws_autoscaling_schedule"
BUCKET, LIFECYCLE = "aws_s3_bucket", "aws_s3_bucket_lifecycle_configuration"
GROUP_OF = re.compile(r"aws_autoscaling_group\.([A-Za-z0-9_-]+)\.(?:name|id)")
TF_KINDS: dict[str, ResourceKind] = {
    "aws_autoscaling_group": "ec2_asg",
    "aws_db_instance": "rds",
    "aws_ebs_volume": "ebs",
    "aws_s3_bucket": "s3",
    "aws_instance": "ec2",
}


@dataclass(frozen=True)
class TfRef:
    file: str
    address: str
    kind: ResourceKind
    schedules: dict


def scan_terraform(estate_dir: Path) -> dict[str, TfRef]:
    texts: dict[str, str] = {}
    schedules: dict[str, dict] = {}  # by group: they may be in different files
    unsure = False  # a schedule may be somewhere that is not read, or of a group that is not clear
    for path in sorted(estate_dir.iterdir()):
        if not path.is_file() or not path.name.endswith((*locate.NATIVE, *locate.JSON)):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            if path.name.endswith(locate.JSON):
                raise ValueError("it is JSON")
            scheduled = hcl.block_names(text, "resource", SCHEDULE)
        except ValueError as exc:  # its resources then have no code, and get no pull request
            log.warning("%s is not read: %s", path.name, exc)
            unsure = unsure or SCHEDULE in text
            continue
        texts[path.name] = text
        for labels in scheduled:
            group = hcl.get_attribute(text, "resource", labels, "autoscaling_group_name") or ""
            named = GROUP_OF.fullmatch(group)
            if not named:
                unsure = True
                continue
            rec = (hcl.get_attribute(text, "resource", labels, "recurrence") or "").strip('"')
            tz = (hcl.get_attribute(text, "resource", labels, "time_zone") or "").strip('"')
            entry = schedules.setdefault(named.group(1), {"time_zone": tz})
            size = hcl.get_attribute(text, "resource", labels, "desired_capacity") or "0"
            if size.isdecimal():  # else a variable: there is a schedule, of an unknown size
                entry["up" if int(size) > 0 else "down"] = rec
    nobody_knows = {"unsure": True} if unsure else {}  # counts as scheduled, so none is proposed
    refs: dict[str, TfRef] = {}
    for file, text in texts.items():
        for tf_type, kind in TF_KINDS.items():
            for labels in hcl.block_names(text, "resource", tf_type):
                name = labels[1]
                refs[name.replace("_", "-")] = TfRef(
                    file=file,
                    address=f"{tf_type}.{name}",
                    kind=kind,
                    schedules=schedules.get(name, nobody_knows),
                )
    return refs


@dataclass(frozen=True)
class Found:
    """One resource of the plan, with every set of tags that a guardrail must allow."""

    unit: Unit
    tags: list[TagSet]
    lifecycle: bool = True  # S3 only: it has rules of its own, or that is not certain

    @property
    def name(self) -> str:
        return self.unit.name.replace("_", "-")


def _has_rules(bucket: planjson.Instance, side: planjson.Side) -> bool:
    """Whether a bucket has a lifecycle, by the plan. Not certain counts as yes."""
    if bucket.values.get("lifecycle_rule"):
        return True
    own = {bucket.values.get("id"), bucket.values.get("bucket")} - {None}
    return any(not own or i.values.get("bucket") in (None, *own) for i in side.of(LIFECYCLE))


def found_in(side: planjson.Side) -> list[Found]:
    """Every resource that the plan says runs or stores something: one for each block of code."""
    view = diff_collector.view(side)
    rows = diff_collector.compare(view, view).before
    out = [Found(u, view.tags_of(u)) for u in rows.values()]
    defaults = side.config is None or side.config.default_tags
    for i in side.of(BUCKET):
        tags = diff_collector.tags_of(i, defaults)
        region = planjson.region(i, side)
        unit = Unit(i.address, i.type, i.name, region, i.group, i.module, tags=tags[0])
        out.append(Found(unit, [tags], _has_rules(i, side)))
    return sorted(out, key=lambda f: f.unit.address)


def _no_fix(f: Found, names: Counter[str], refs: dict[str, TfRef]) -> str | None:
    """Why the sweep does not edit the code of a resource. Its figure does not depend on that."""
    u, ref = f.unit, refs.get(f.name)
    if u.module:
        return "it is in a module, whose code may be of other resources too"
    if not u.in_root:
        return "its instances differ, and have the same code"
    if names[f.name.casefold()] > 1:  # its branch would have the same name
        return f"more than one resource has the name {f.name}"
    if ref is None or ref.address != u.address:
        return "it is not certain where it is written"
    return None


def _unusable(f: Found) -> str | None:
    """Why a resource gets no figure, before its metrics are looked for."""
    u = f.unit
    if u.tf_type not in TF_KINDS:
        return "the sweep does not read this kind of resource yet"
    if u.missing:
        return f"the plan does not say its {', '.join(u.missing)}"[:200]
    if not u.region:
        return "the plan does not say its region"
    if TF_KINDS[u.tf_type] not in ("ebs", "s3") and not u.instance_type:
        return "it has more than one instance type"
    if u.several_sizes:
        return "its schedules give it several sizes, so its load is of no one size"
    return None


def _stored(f: Found, kind: ResourceKind, tel: dict | None) -> tuple[float, str] | str:
    """(TB, class) of a volume or a bucket, or why that is not known."""
    if kind == "ebs":
        assert f.unit.storage_gb is not None and f.unit.storage_type is not None  # not `missing`
        return f.unit.storage_gb * f.unit.count / GB_PER_TB, f.unit.storage_type
    held = {k: v for k, v in ((tel or {}).get("stored_gb") or {}).items() if v}
    if len(held) != 1:
        return "its metrics do not say how much it stores" if not held else "it has several classes"
    ((storage_class, gb),) = held.items()
    return gb / GB_PER_TB, storage_class


def _load(ctx: RunContext, f: Found, only: bool) -> tuple[dict | None, str | None, bool]:
    """The metrics of a resource, why they cannot be used, and whether there are none. `only`: no
    other resource has its name."""
    problem, tel, key, missing = None, None, None, False
    keys = telemetry.keys(f.unit.address, ctx.project, f.name if only else "", ctx.alone)
    try:
        key, tel = metrics.find(ctx.data_dir / "metrics", keys)
        if tel is None:
            missing = True
            file = next((k.file for k in keys), "for it, as its address is too long for a name")
            problem = f"no metrics series {file}.json" if keys else f"no metrics series {file}"
            if f.unit.in_root and not only:
                problem += f"; more than one resource has the name {f.name}"
        elif tel["synthetic"] is not (ctx.origin == "synthetic"):
            what = "synthetic" if tel["synthetic"] else "not synthetic"
            problem = f"its metrics say they are {what}, and this run is of {ctx.origin} data"
        elif tel["start"] > ctx.now and ctx.origin == "customer":
            problem = "its metrics start in the future"
        elif metrics.too_old(tel, ctx.now, ctx.policy.thresholds["lookback_days"]):
            problem = f"its metrics end on {metrics.end(tel):%Y-%m-%d}, before the look-back period"
    except metrics.MetricsError as exc:
        problem = f"its metrics cannot be used: {exc}"
    path = ctx.data_dir / "metrics" / f"{key.file}.json" if key else None
    raw = path.read_bytes() if path else None
    ctx.ledger.append(
        state=ctx.state,
        kind="tool_call",
        agent="collector",
        tool="metrics.load",
        detail={
            "resource_id": f.unit.address,
            "file": key.file if key else None,
            "sha256": hashlib.sha256(raw).hexdigest() if raw else None,
            "found": tel is not None,
            "problem": problem,
        },
    )
    return (None, problem, missing) if problem else (tel, None, False)


def _ran(tel: dict, window_days: int) -> tuple[int, float] | None:
    """(the most instances at one time, instance-hours in a year), as in the look-back period. The
    hours are of whole weeks: a part of a week has too many or too few weekends."""
    running = (tel["running"] or [])[-window_days * 24 :]
    if not running:
        return None
    weeks = running[-(len(running) // WEEK * WEEK) :] if len(running) >= WEEK else running
    return math.ceil(max(running)), sum(weeks) / len(weeks) * HOURS_PER_YEAR


def _facts(
    ctx: RunContext, f: Found, ref: TfRef | None, no_fix: str | None, only: bool
) -> ResourceFacts | str:
    """The facts, or why there are none."""
    th = ctx.policy.thresholds
    kind = TF_KINDS[f.unit.tf_type]
    tel, problem, missing = _load(ctx, f, only)
    stores = kind in ("ebs", "s3")
    if tel is None and not (kind == "ebs" and missing):
        return problem or "no metrics series"
    size = _stored(f, kind, tel) if stores else None
    if isinstance(size, str):
        return size
    tel = tel or {}
    ran = None if stores else _ran(tel, th["lookback_days"])
    if not stores and ran is None:
        return "its metrics do not say how many instances ran"
    idle = tel.get("unattached_days")
    u = f.unit
    assert u.region  # checked in `_unusable`
    rid = f.unit.address if no_fix else f.name
    resource = Resource(
        resource_id=rid,
        kind=kind,
        region=u.region,
        instance_type=None if stores else u.instance_type,
        count=ran[0] * u.copies if ran else 1,  # the series does not count a standby
        storage_tb=size[0] if size else None,
        storage_class=size[1] if size else None,
        attached=False if kind == "ebs" and idle else None,
        tags=u.tags,
        tf_file=ref.file if ref and not no_fix else None,
        tf_address=u.address,
    )
    series = (tel.get(k) for k in ("running", "cpu", "gpu", "requests"))
    util = summarise(
        rid,
        tel.get("start") or ctx.now,
        *series,
        window_days=th["lookback_days"],
        min_datapoints=th["min_datapoints"],
        idle_cpu=th["idle_cpu_p95"],
        time_zone=REGION_TIME_ZONES.get(u.region, "UTC"),
    )
    # Of a resource without certain code nobody knows whether it has a schedule: none is proposed.
    schedules = ref.schedules if ref and not no_fix else {"unsure": True}
    meta = {"schedules": schedules, "unattached_days": idle or 0, "lifecycle": f.lifecycle}
    meta |= {"no_fix": no_fix} if no_fix else {}
    if tel.get("running"):  # times of day are read as they are where the data ends
        meta["until"] = metrics.end(tel)
        used = min(len(tel["running"]), th["lookback_days"] * 24)
        meta["since"] = meta["until"] - timedelta(hours=used)
    hours = ran[1] * u.copies if ran else None
    return ResourceFacts(resource, util, hours, meta, tuple(f.tags))


def _with(f: Found, later: Found | None) -> Found:
    """A resource with what the code gives it too, though nobody has applied it yet."""
    if later is None:
        return f
    tags = f.tags + [t for t in later.tags if t not in f.tags]
    return Found(f.unit, tags, f.lifecycle or later.lifecycle)


def _pending(side: planjson.Side, after: planjson.Side | None) -> set[str]:
    """What an apply would change. A fix edits the code, so it must be what runs."""
    if after is None:
        return set()
    sides = diff_collector.view(side), diff_collector.view(after)
    return {ch.address for ch in diff_collector.compare(*sides).changes if ch.carbon_relevant}


def collect(
    ctx: RunContext, side: planjson.Side, after: planjson.Side | None = None
) -> tuple[list[ResourceFacts], list[tuple[str, str]]]:
    """Facts for every resource that is certain, and (address, reason) for each of the others.
    `side` is what runs, and `after` what runs once the plan is applied, if that is another."""
    refs = scan_terraform(ctx.estate_dir)
    ctx.ledger.append(
        state=ctx.state,
        kind="tool_call",
        agent="collector",
        tool="hcl.scan",
        detail={
            "resources": len(refs),
            "schedules_unsure": any("unsure" in r.schedules for r in refs.values()),
        },
    )
    all_found = found_in(side)
    if after is not None:  # a protection in the code protects before it is applied, too
        later = {f.unit.address: f for f in found_in(after)}
        all_found = [_with(f, later.get(f.unit.address)) for f in all_found]
    pending = _pending(side, after)
    names = Counter(f.name.casefold() for f in all_found if not f.unit.module)
    facts: list[ResourceFacts] = []
    skipped: list[tuple[str, str]] = []
    for f in all_found:
        why = _unusable(f)
        if not why and f.unit.address in pending:
            why = "what runs is not what the code says: a change was not applied"
        no_fix = _no_fix(f, names, refs)
        only = f.unit.in_root and names[f.name.casefold()] == 1
        got = why if why else _facts(ctx, f, refs.get(f.name), no_fix, only)
        if isinstance(got, str):
            skipped.append((f.unit.address, got))
            continue
        facts.append(got)
    return sorted(facts, key=lambda x: x.resource.resource_id), skipped
