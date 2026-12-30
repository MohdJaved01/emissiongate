"""Reporter (gate): the sticky PR comment. Numbers from core; wording from the template only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from emissiongate.contracts import (
    GateResult,
    Platform,
    Projection,
    ResourceChange,
    SourceBlock,
    in_project,
)
from emissiongate.core import approval, fleet, locate
from emissiongate.core.factors import Factors
from emissiongate.core.methodology import METHODOLOGY_VERSION, SCOPE
from emissiongate.core.runs import USAGE_BASED
from emissiongate.core.verdict import conclusion, factor_range, totals
from emissiongate.report.render import published_delta, render
from emissiongate.report.sanitize import INVALID, checked, code, plain, text
from emissiongate.tools.scm import MARKER, MAX_ANNOTATIONS, Annotation

STATUS = {
    "pass": ("✅", "pass"),
    "pass_with_warning": ("⚠️", "pass, with a warning"),
    "ack_required": ("❌", "carbon acknowledgement required"),
    "accepted": ("✅", "increase accepted by a human"),
    "not_evaluated": ("⚪", "not evaluated"),
}


GLASS = ("🚨", "increase let through by break-glass")


def _status(result: GateResult) -> tuple[str, str]:
    glass = result.status == "accepted" and result.accepted_how == "break_glass"
    return GLASS if glass else STATUS[result.status]


def _asked(result: GateResult, gate_cfg: dict, platform: Platform) -> list[str]:
    """What the policy asks of whoever accepts this increase, in words of the engine."""
    dirs = approval.directories(result)
    return approval.describe(approval.needs(result.projections, gate_cfg, dirs, platform))


def _hours(text: str | None) -> str:
    if text is None:
        return "?"
    try:
        h = float(text)
    except ValueError:
        return text
    return "24×7" if abs(h - 8760.0) < 0.5 else f"{h:,.0f} h/yr"


_KINDS = {
    "instance_type": "instance_type",
    "region": "region",
    "count": "number",
    "size_gb": "number",
    "hours_per_year": "number",
    "type": "volume_type",
}


# GitHub refuses a comment over 65,536 characters, and a real plan can change hundreds of resources.
# Each list shows this many and says how many more there are; every total covers all of them.
MAX_LISTED = 40
MAX_PROJECTS = 30  # sections in one comment


def _checked(attrs: dict[str, str]) -> dict[str, str]:
    """Plan attribute values in their expected formats, for display (THREAT_MODEL B5)."""
    return {k: checked(_KINDS[k], v) if k in _KINDS else v for k, v in attrs.items()}


def _machine(name: str) -> str:
    if name.startswith("fargate"):
        kind, _, size = name.partition(".")
        cpu, _, mib = size.partition("-")
        if cpu.isdigit() and mib.isdigit():
            arm = " arm64" if kind != "fargate" else ""
            return f"Fargate{arm} {int(cpu) / 1024:g} vCPU {int(mib) / 1024:g} GB"
    return name


SHOWN = 4  # types of one group; a mixed instances policy can list dozens


def _machines(attrs: dict[str, str]) -> str | None:
    """`3 × r5.large.search (data) + 3 × m5.large.search (masters)`; None if it runs none."""
    if "nodes" not in attrs:
        name = attrs.get("instance_type")
        return f"{attrs.get('count', '?')} × {_machine(name)}" if name else None
    out = []
    for g in fleet.parse(attrs["nodes"]) or ():
        counts = {n for _, n in g.options}
        listed = [f"{'' if len(counts) == 1 else f'{n} × '}{_machine(t)}" for t, n in g.options]
        if len(listed) > SHOWN:
            listed = [*listed[: SHOWN - 1], f"{len(listed) - SHOWN + 1} other types"]
        names = " or ".join([", ".join(listed[:-1]), listed[-1]] if len(listed) > 1 else listed)
        times = f"{next(iter(counts))} × " if len(counts) == 1 else ""
        out.append(f"{times}{names}{f' ({g.role})' if g.role else ''}")
    return " + ".join(out) or INVALID


def describe(c: ResourceChange) -> str:
    a, b = _checked(c.after), _checked(c.before)
    if c.change == "added":
        if runs := _machines(a):
            return f"added: {runs}, {a['region']}, {_hours(a.get('hours_per_year'))}"
        size = f"{a.get('size_gb', '?')} GB {a.get('type', '')}"
        return f"added: {a.get('count', '1')} × {size}, {a['region']}"
    if c.change == "removed":
        if runs := _machines(b):
            return f"removed: {runs}, {b['region']}"
        return f"removed: {b.get('count', '1')} × {b.get('size_gb', '?')} GB, {b['region']}"
    parts = []
    labels = {
        "count": "count",
        "instance_type": "type",
        "region": "region",
        "size_gb": "size GB",
        "type": "volume type",
    }
    if "nodes" in a or "nodes" in b:
        labels = {"region": "region"}
        if _machines(b) != _machines(a):
            parts.append(f"{_machines(b)} → {_machines(a)}")
        elif b.get("nodes") != a.get("nodes"):
            parts.append("other types in its list")
    for key, label in labels.items():
        if b.get(key) != a.get(key):
            parts.append(f"{label} {b.get(key)} → {a.get(key)}")
    if b.get("hours_per_year") != a.get("hours_per_year"):
        parts.append(f"hours {_hours(b.get('hours_per_year'))} → {_hours(a.get('hours_per_year'))}")
    if b.get("sizes") != a.get("sizes"):
        parts.append("the sizes its schedules set")
    return "changed: " + ", ".join(parts)


def _assumed(result: GateResult, gate_cfg: dict) -> tuple[float, float, float]:
    """(lowest, highest, GPU load) the figures were made with, as the evaluation states them."""
    low, high = result.assumed_band or gate_cfg["assumed_utilisation_band"]
    gpu = result.assumed_gpu
    return low, high, gate_cfg["assumed_gpu_utilisation"] if gpu is None else gpu


def assumptions_differ(result: GateResult, gate_cfg: dict) -> bool:
    now = (*gate_cfg["assumed_utilisation_band"], gate_cfg["assumed_gpu_utilisation"])
    assumed = any(p.basis == "assumed" and p.quantified for p in result.projections)
    return assumed and tuple(map(float, now)) != tuple(map(float, _assumed(result, gate_cfg)))


def _groups(side: dict[str, str], factors: Factors) -> tuple[fleet.Nodes, ...]:
    """What one side of a change runs, if all of it has figures."""
    if "nodes" in side:
        groups = fleet.parse(side["nodes"]) or ()
    else:
        groups = (fleet.Nodes(((side.get("instance_type", ""), 1),)),)
    return groups if all(factors.has_instance(t) for g in groups for t in g.types) else ()


def basis(
    p: Projection,
    change: ResourceChange,
    assumed: tuple[float, float, float],
    factors: Factors,
    lookback_days: int,
) -> str:
    text = _load(p, change, assumed, factors, lookback_days)
    sides = (_groups(change.before, factors), _groups(change.after, factors))
    types = [t for groups in sides for g in groups for t in g.types]
    if any("|" in side.get("nodes", "") for side in (change.before, change.after)):
        text += "; mean of the types it may run, the range covers each"
    if all(factors.instance(t).value.rated for t in types):
        return text
    return f"{text}; processor not rated by CCF, its average is used"


def _load(
    p: Projection,
    change: ResourceChange,
    assumed: tuple[float, float, float],
    factors: Factors,
    lookback_days: int,
) -> str:
    if ".aws_ebs_volume." in f".{p.address}":
        return "configuration (storage size and class; no utilisation needed)"
    if p.basis == "assumed":
        lo, hi, gpu = assumed
        default = factors.constant("default_cpu_utilization").value
        band = {"assumed_utilisation_band": [lo, hi]}
        sides = (_groups(change.before, factors), _groups(change.after, factors))
        if any(len(s) > 1 for s in sides) and any(len(s) == 1 and not s[0].role for s in sides):
            # one side is a group beside which there was none: its role is the other side's first
            named = next(s[0].role for s in sides if len(s) > 1)
            sides = tuple((replace(s[0], role=named),) if len(s) == 1 else s for s in sides)  # type: ignore[assignment]
        loads = fleet.assumed_loads(factors, *sides, band) or {"": (lo, default, hi)}
        cpus = {cpu for _, cpu, _ in loads.values()}
        single = all(len(set(g.types)) == 1 for s in sides for g in s)
        source = "burstable baseline, CCF" if single else "mean of its types, CCF"
        if default in cpus:
            source = "CCF default" if len(cpus) == 1 else f"CCF default; {source}"
        shown = (
            f"{cpus.pop():.0%}"
            if len(cpus) == 1
            else ", ".join(
                f"{cpu:.0%}{f' {role}' if role else ''}" for role, (_, cpu, _) in loads.items()
            )
        )
        several = [x for x in ("nodes", "sizes") if x in change.before or x in change.after]
        why = {"nodes": "several types or groups", "sizes": "several sizes"}
        why_text = f"{why[several[0]]}: telemetry is not used" if several else "no telemetry"
        return (
            f"**assumed** ({why_text}): CPU {shown} ({source}), GPU {gpu:.0%}; "
            f"range {min(x[0] for x in loads.values()):.0%}–{max(x[2] for x in loads.values()):.0%}"
        )
    if p.basis == "observed_projected":
        return "observed, projected (total work held constant)"
    return f"observed (telemetry of up to {lookback_days} days)"


def _usage_based(address: str) -> bool:
    return address.rsplit("[", 1)[0].rpartition(".")[0].rpartition(".")[2] in USAGE_BASED


def _sections(
    result: GateResult,
    shown: list[dict],
    rows: list[dict],
    not_quantified: list[Projection],
    other: list[ResourceChange],
) -> list[dict]:
    """One per project: those not evaluated first, then by the size of their change."""
    out = []
    for p in result.projects:
        mine = [r for r in rows if r["project"] == p.name]
        out.append(
            {
                "p": p,
                "net": sum(r["delta"] for r in mine),
                "rows": [r for r in shown if r["project"] == p.name],
                "quantified": len(mine),
                "not_quantified": [x for x in not_quantified if x.project == p.name],
                "other": [x for x in other if x.project == p.name],
            }
        )
    out.sort(key=lambda s: (s["p"].reason is None, -abs(s["net"]), s["p"].name))
    return out[:MAX_PROJECTS]


# The second values for the grid, by their name in a figure's provenance (core/factors.py), and the
# credit that a licence asks for.
OTHER_GRIDS = {"ember": ("Ember", "", " (CC BY 4.0)"), "egrid": ("EPA eGRID", " by subregion", "")}


def _other_source(result: GateResult, credit: bool = False) -> str:
    """The second grid values behind the ranges, each with the years of its values."""
    used = sorted({v.source.partition("@")[::2] for p in result.projections for v in p.provenance})
    out = []
    for key, (name, area, licence) in OTHER_GRIDS.items():
        if years := [checked("number", year) for k, year in used if k == key]:
            out.append(f"{name} {', '.join(years[:5])}{area}{licence if credit else ''}")
    return " and ".join(out)


def _one_grid(result: GateResult) -> int:
    """Figures with a range from their processors only: there is no second value for the grid."""
    return sum(
        p.quantified
        and (p.kg_co2e_yr_factors_high or 0.0) - (p.kg_co2e_yr_factors_low or 0.0) > 1e-9
        and not any(v.source.partition("@")[0] in OTHER_GRIDS for v in p.provenance)
        for p in result.projections
    )


def _single(result: GateResult) -> int:
    """How many figures have no other published value: their range has no width."""
    return sum(
        p.quantified
        and (p.kg_co2e_yr_factors_high or 0.0) - (p.kg_co2e_yr_factors_low or 0.0) <= 1e-9
        and p.kg_co2e_yr_after != p.kg_co2e_yr_before
        for p in result.projections
    )


MAX_CHECK_NOTES = 10
PRICES = {
    "aws-price-list": "AWS list prices{as_of}: on demand, Linux",
    "billing": "effective prices in your billing export{as_of}",
    "synthetic": "synthetic prices",
}


def _priced(result: GateResult) -> str:
    """Fixed wording for where the prices are from; the date has a checked form."""
    if result.price_source is None:
        return ""
    as_of = f" of {result.price_as_of}" if result.price_as_of else ""
    return PRICES[result.price_source].format(as_of=as_of)


def net_over(result: GateResult, gate_cfg: dict) -> str:
    """Which threshold the whole change reaches: "ack", "warn" or neither."""
    for name in ("ack", "warn"):
        if result.net_kg_co2e_yr >= float(gate_cfg[f"{name}_kg_co2e_yr"]):
            return name
    return ""


def gate_comment(
    result: GateResult,
    gate_cfg: dict,
    factors: Factors,
    lookback_days: int,
    runtime_s: float,
    energy_wh: float | None,
    energy_label: str | None,
    reason: str | None,
    notes: list[str] | None = None,
    publish_run_id: str | None = None,
    platform: Platform = "github",
) -> str:
    icon, label = _status(result)
    by_addr = {(p.project, p.address): p for p in result.projections}
    rows = []
    for c in result.changes:
        if not c.carbon_relevant:
            continue
        p = by_addr.get((c.project, c.address))
        if p is None or not p.quantified:
            continue
        delta = published_delta(p.kg_co2e_yr_before, p.kg_co2e_yr_after)
        rows.append(
            {
                "address": c.address,
                "project": c.project,
                "what": describe(c),
                "basis": basis(p, c, _assumed(result, gate_cfg), factors, lookback_days),
                "p": p,
                "delta": delta,
            }
        )
    not_quantified = [p for p in result.projections if not p.quantified]
    other = [c for c in result.changes if not c.carbon_relevant and c.change != "unchanged"]
    assumed = any(p.basis == "assumed" and p.quantified for p in result.projections)
    kwh = sum(p.kwh_yr_delta for p in result.projections if p.quantified)
    costs = [p.usd_yr_delta for p in result.projections]  # none if not quantified
    known = [c for c in costs if c is not None]
    net = sum(r["delta"] for r in rows)
    long = len(rows) > MAX_LISTED
    seen = sum(1 for c in result.changes if c.change != "unchanged")
    shown = sorted(rows, key=lambda r: -abs(r["delta"]))[:MAX_LISTED] if long else rows
    return render(
        "gate_comment.md.j2",
        sections=_sections(result, shown, rows, not_quantified, other),
        evaluated=sum(1 for p in result.projects if not p.reason),
        projects_left_out=max(len(result.projects) - MAX_PROJECTS, 0),
        marker=MARKER,
        icon=icon,
        label=label,
        r=result,
        net=net,
        assumed=assumed,
        kwh=kwh,
        usd=None if costs and not known else sum(known),  # nothing changed costs nothing
        cost_rows=len(costs),
        cost_unknown=len(costs) - len(known),
        rows=shown,
        quantified=len(rows),
        listed=max(MAX_LISTED // max(len(result.projects), 1), 3),
        suggestions=result.suggestions,
        not_quantified=not_quantified,
        other=other,
        usage_based=_usage_based,
        factor_range=factor_range(result.projections),
        single=_single(result),
        other_source=_other_source(result),
        credited_source=_other_source(result, credit=True),
        one_grid=_one_grid(result),
        asked=_asked(result, gate_cfg, platform) if result.status == "ack_required" else [],
        glass=approval.BreakGlass.of(gate_cfg),
        over=net_over(result, gate_cfg),
        methodology=result.methodology_version or METHODOLOGY_VERSION,
        priced=_priced(result),
        scope=SCOPE,
        seen=seen,
        gate=gate_cfg,
        reason=reason,
        factors_source=factors.source,
        runtime_s=runtime_s,
        energy_wh=energy_wh,
        energy_label=energy_label,
        notes=notes or [],
        publish_run_id=publish_run_id,
        platform=platform,
        named_only=platform in approval.NAMED_ONLY,
        unevaluated_conclusion=conclusion("not_evaluated", gate_cfg),
    )


def check_output(
    result: GateResult,
    gate_cfg: dict,
    reason: str | None,
    factors_source: str,
    publish_run_id: str,
    evidence_event_id: int,
    commented: bool = True,
    notes: Sequence[str] = (),
) -> tuple[str, str]:
    """(title, summary) for the check run: fixed wording, core numbers, escaped text, provenance."""
    _, label = _status(result)
    net = result.net_kg_co2e_yr
    if result.status == "not_evaluated":
        title = "not evaluated"
        code_of = f" (`{result.reason_code}`)" if result.reason_code else ""
        lines = [f"Not evaluated: {text(reason or 'no reason recorded')}{code_of}."]
    else:
        title = f"{label}: {net:+.1f} kgCO2e/yr"
        lines = [
            f"Net change {net:+.1f} kgCO2e/yr (range {result.net_kg_co2e_yr_low:+.1f} to "
            f"{result.net_kg_co2e_yr_high:+.1f}).",
            f"Thresholds: warning at {float(gate_cfg['warn_kg_co2e_yr']):,.0f}, acknowledgement at "
            f"{float(gate_cfg['ack_kg_co2e_yr']):,.0f} kgCO2e/yr (policy).",
        ]
        if found := factor_range(result.projections):
            lines.insert(
                1,
                f"With the other published factors: {found[0]:+.1f} to {found[1]:+.1f} "
                "kgCO2e/yr. The thresholds use the net change.",
            )
    seen = sum(1 for c in result.changes if c.change != "unchanged")
    quantified = sum(1 for p in result.projections if p.quantified)
    lines.append(f"Coverage: {seen} changed resources seen, {quantified} quantified.")
    if result.projects:
        failed = sum(1 for p in result.projects if p.reason)
        lines.append(f"Projects: {len(result.projects)} changed, {failed} not evaluated.")
    if result.reason_code and result.status != "not_evaluated":
        lines.append(f"Not all of it was evaluated (`{result.reason_code}`).")
    lines += [
        f"Rule {code(x.rule)}: {x.net_kg_co2e_yr:+.1f} kgCO2e/yr, at or above its threshold of "
        f"{x.threshold_kg_co2e_yr:,.0f}."
        for x in result.exceeded[:MAX_CHECK_NOTES]
    ]
    if result.accepted_by:
        how = (
            "Let through by break-glass, by"
            if result.accepted_how == "break_glass"
            else ("Accepted by")
        )
        lines.append(f"{how} {checked('login', result.accepted_by)} on this commit.")
    elif result.status == "ack_required":
        if asked := _asked(result, gate_cfg, "github"):  # nothing else has checks
            lines.append(f"The policy asks: {'; '.join(text(x) for x in asked)}.")
        if result.not_accepted:
            why = "; ".join(text(x) for x in result.not_accepted)
            lines.append(f"The acceptance on this commit does not count: {why}.")
    projections = (
        f", projections `#{result.projection_event_id}`" if result.projection_event_id else ""
    )
    lines.append(
        f"Provenance: methodology {result.methodology_version or METHODOLOGY_VERSION}, "
        f"Cloud Carbon Footprint coefficients ({code(factors_source)}), grid tier "
        f"`annual`. Ledger: publish run {code(publish_run_id)} (evaluation read at event "
        f"#{evidence_event_id}); evaluation run "
        f"{code(result.ledger_run_id)}{projections}."
    )
    lines.append(f"Data origin: {result.data_origin or 'not declared'}.")
    if notes:
        shown = [f"- {text(n, 300)}" for n in notes[:MAX_CHECK_NOTES]]
        if len(notes) > MAX_CHECK_NOTES:
            shown.append(f"- and {len(notes) - MAX_CHECK_NOTES} more, in the evidence artefact")
        lines.append("\n".join(["Notes:", "", *shown]))
    lines.append(
        "The pull request comment has the breakdown and suggestions."
        if commented
        else "The breakdown and suggestions are in the publish job's evidence artefact."
    )
    return title, "\n\n".join(lines)


def annotations(
    result: GateResult,
    sources: Mapping[str, Sequence[SourceBlock]],
    added: Mapping[str, frozenset[int]],
    outcome: str,
    gate_cfg: dict,
    factors: Factors,
    publish_run_id: str,
) -> list[Annotation]:
    """One per resource, on the first line the pull request adds to it; the largest changes first.

    `sources` is untrusted: a path or a line that the platform does not list as added is not used.
    A resource without such a line (a removal, or a value set elsewhere) is in the comment only.
    """
    changed = {in_project(c.project, c.address): c for c in result.changes}
    event = f" event {result.projection_event_id}" if result.projection_event_id else ""
    found = []
    for p in result.projections:
        key = in_project(p.project, p.address)
        where = locate.first_added(sources.get(key, ()), added)
        if where is None or key not in changed:
            continue
        name = f"{plain(p.project)}: {plain(p.address)}" if p.project else plain(p.address)
        if p.quantified:
            delta = published_delta(p.kg_co2e_yr_before, p.kg_co2e_yr_after)
            title = f"{delta:+,.1f} kgCO2e/yr"
            if p.basis == "assumed":
                band = totals([p])
                title += f" (assumed utilisation, range {band.low:+,.1f} to {band.high:+,.1f})"
            body = f"{name} {describe(changed[key])}."
        else:
            delta, title = 0.0, "carbon not quantified"
            body = f"{name}: {plain(p.reason or 'no reason recorded')}."
        message = (
            f"{body} Estimated with Cloud Carbon Footprint coefficients ({factors.source}), "
            f"annual grid tier; data origin {result.data_origin or 'not declared'}; "
            f"ledger: publish run {plain(publish_run_id)}, evaluation run "
            f"{plain(result.ledger_run_id)}{event}."
        )
        level = "notice" if outcome == "success" else "warning"
        found.append((-abs(delta), key, Annotation(*where, level, title, message)))
    return [a for _, _, a in sorted(found, key=lambda x: x[:2])][:MAX_ANNOTATIONS]


def check_unusable() -> tuple[str, str]:
    return (
        "evaluation unusable",
        "The evaluate job's artefact was missing, malformed, or not for this commit, so no result "
        "is published and this check fails closed. The publish job's log and ledger say why.",
    )


def check_configuration(problem: str) -> tuple[str, str]:
    return (
        "configuration not usable",
        f"The gate's configuration cannot be used: {text(problem, 1000)}. "
        "Nothing is evaluated with a default in its place, so this check fails until it is fixed. "
        "`emissiongate config validate` checks the file.",
    )


def check_unconfirmed(problem: str) -> tuple[str, str]:
    return (
        "GitHub did not answer",
        f"The gate {text(problem)}, so it cannot tell whether this evaluation may be trusted. The "
        "check fails until a run can confirm it: run the publish workflow again.",
    )


def check_untrusted_workflow(problem: str) -> tuple[str, str]:
    return (
        "not trusted: workflow files changed",
        f"This pull request's evaluation cannot be trusted: {text(problem)}. A `pull_request` run "
        "uses the pull request's own workflow files, so it could have produced any result. The "
        "check fails closed; a maintainer reviews the workflow change and merges it on its own.",
    )
