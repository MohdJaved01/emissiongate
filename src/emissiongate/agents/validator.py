"""Validator: render the decided template, prove it with tofu, repair at most N times, draft the PR.

No PR draft without a passing fmt/validate/plan (AGENTS.md invariant 7). When repairs are spent the
candidate is escalated with the plan error attached; it never loops.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from emissiongate.agents import collector, diff_collector
from emissiongate.agents.context import RunContext
from emissiongate.contracts import (
    Candidate,
    DataOrigin,
    PatchDecision,
    PlanResult,
    PullRequestDraft,
    Resource,
)
from emissiongate.core import delivery, locate, patches, planjson, projection
from emissiongate.core.interventions import ResourceFacts
from emissiongate.core.patches._common import tf_name
from emissiongate.tools.tf import Workspace

RepairFn = Callable[[Candidate, PatchDecision, PlanResult, int], PatchDecision | None]


@dataclass
class Validation:
    candidate: Candidate
    decision: PatchDecision
    attempts: list[PlanResult] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    base: dict[str, str] = field(default_factory=dict)  # git's name of what each one replaces
    addresses: list[str] = field(default_factory=list)  # what a suppression of it may name
    diff: str = ""
    ok: bool = False
    error: str | None = None
    event_ids: list[int] = field(default_factory=list)

    @property
    def first_attempt_ok(self) -> bool:
        return bool(self.attempts) and self.attempts[0].ok


def unified_diff(path: str, old: str, new: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.replace("\r\n", "\n").splitlines(keepends=True),
            new.replace("\r\n", "\n").splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def offline_repair(
    candidate: Candidate, decision: PatchDecision, result: PlanResult, attempt: int
) -> PatchDecision | None:
    """Rule-based repair: retry with the next allowed value of the first parameter."""
    opt = candidate.options[0]
    current = decision.params.get(opt.name)
    remaining = [v for v in opt.allowed if v != current]
    if attempt == 2:
        # An injected failure only affects the first render; the same params are retried once.
        return decision
    if not remaining:
        return None
    params = dict(decision.params) | {opt.name: remaining[0]}
    return decision.model_copy(update={"params": params, "rationale": "offline repair"})


def _edits_only_it(estate_dir: Path, resource: Resource, template: str) -> str | None:
    """Why the edit would not be of this resource alone, by the code; None if it is."""
    kind, _, name = (resource.tf_address or "").partition(".")
    if template not in ("rightsize", "graviton") or kind != "aws_autoscaling_group":
        return None
    texts: dict[str, str | None] = {}
    for path in estate_dir.iterdir():
        if path.is_file() and path.name.endswith((*locate.NATIVE, *locate.JSON)):
            texts[path.name] = path.read_bytes().decode("utf-8", errors="replace")
    if locate.template_users(texts, name) != {f"resource.{kind}.{name}"}:
        return "its launch template is not used by it alone, or that is not certain"
    if locate.file_of(texts, f"{locate.TEMPLATE}.{name}") != resource.tf_file:
        return "its launch template is not written once, in the same file"
    return None


def _is_another(r: Resource, found: collector.Found) -> str | None:
    """Why the code is not that of the plan the figures are from: another directory, or another
    commit. A fix computed for one must not be written into the other."""
    u = found.unit
    stores = r.instance_type is None
    size = None if u.storage_gb is None else u.storage_gb * u.count / collector.GB_PER_TB
    pairs = [("region", u.region, r.region)]
    if not stores:
        pairs.append(("type", u.instance_type, r.instance_type))
    elif r.kind == "ebs":
        pairs += [("type", u.storage_type, r.storage_class), ("size", size, r.storage_tb)]
    for what, code, plan in pairs:
        if code != plan:
            return f"the {what} in the code is not the one in the plan"
    code, plan = (x.get("Environment") for x in (u.tags, r.tags))
    if code and plan and code != plan:
        return f"the code is of the environment {code}, and the plan of {plan}"
    return None


def _edited(resource: Resource, template: str) -> list[Resource]:
    """The resource, and the launch template that a fix of its type edits: a suppression may name
    either."""
    if resource.kind != "ec2_asg" or template not in ("rightsize", "graviton"):
        return [resource]
    address = f"{locate.TEMPLATE}.{tf_name(resource)}"
    return [resource, resource.model_copy(update={"tf_address": address})]


def _guarded(
    ctx: RunContext, resource: Resource, template: str, now: dict | None
) -> tuple[str | None, tuple[str, ...]]:
    """(Why the code refuses a fix, what its tags forbid in one). What runs has the tags that were
    applied; the code may protect it already, and it may be the code of something else
    (invariant 6)."""
    try:
        found = collector.found_in(planjson.planned(now or {}))
    except (planjson.PlanError, RecursionError):
        return "the code cannot be planned as it is", ()
    mine = [f for f in found if f.unit.group == resource.tf_address]
    if len(mine) != 1:
        return "the plan of the code does not show it", ()
    if wrong := _is_another(resource, mine[0]):
        return wrong, ()
    if template == "storage_tier" and mine[0].lifecycle:
        return "the bucket has a lifecycle in the code", ()
    names = _edited(resource, template)
    forbid: list[str] = []
    for known, unclear in mine[0].tags:
        tags = resource.tags | known
        for r in names:
            verdict = ctx.policy.evaluate(r.model_copy(update={"tags": tags}), ctx.today, unclear)
            if template not in verdict.allowed:
                why = ", ".join((*verdict.blocked_by, *verdict.suppressed_by))
                return f"the tags in its code protect it: {why}"[:300], ()
            forbid += verdict.forbid
        if template == "schedule" and (
            unclear & {"*", "Environment"} or not ctx.policy.schedule_allowed(tags)
        ):
            return "the tags in its code are of an environment without schedules, or not clear", ()
    return None, tuple(sorted(set(forbid)))


def _changed(before: planjson.Side, after: planjson.Side) -> tuple[set[str], dict[str, dict]]:
    """(addresses that a fix adds, removes or changes, what they are after it)."""
    old, new = ({i.address: i.raw for i in side.instances} for side in (before, after))
    return {a for a in old.keys() | new.keys() if old.get(a) != new.get(a)}, new


def _has_effect(before: dict | None, after: dict | None, r: Resource, d: PatchDecision) -> bool:
    """Whether the plan of a fix changes this resource as decided, and nothing else with a figure.
    An override file, for example, would leave the fix without effect."""
    try:
        old, new = planjson.planned(before or {}), planjson.planned(after or {})
        changed, now = _changed(old, new)
        name = tf_name(r)
        if d.template == "time_shift":
            up, down = (f"aws_autoscaling_schedule.{name}_{x}" for x in ("up", "down"))
            return changed == {up, down} and now[up]["recurrence"] == d.params["start_cron"]
        if d.template == "storage_tier":
            address = f"aws_s3_bucket_lifecycle_configuration.{name}"
            ((rule,), (move,)) = now[address]["rule"], now[address]["rule"][0]["transition"]
            return (
                changed == {address}
                and not rule.get("expiration")
                and (str(move["days"]), move["storage_class"])
                == (str(int(d.params["transition_days"])), d.params["storage_class"])
            )
        views = diff_collector.view(old), diff_collector.view(new)
        unit = diff_collector.only_change(*views, r.tf_address or "")
        if unit is None or unit.missing:
            return False
        if d.template == "schedule":  # one that is there already, in a module say, would compete
            was = views[0].units[unit.address]
            on, off = d.params["on_cron"], d.params["off_cron"]
            hours = projection.hours_per_year([(on, "", 1), (off, "", 0)])
            return not (was.schedules or was.missing) and abs(unit.hours_per_year - hours) < 0.5
        size = (unit.instance_type or "").removeprefix("db.")
        return size == d.params["target_instance_type"].removeprefix("db.")
    except (planjson.PlanError, RecursionError, LookupError, TypeError, ValueError, AttributeError):
        return False


def validate(
    ctx: RunContext,
    ws: Workspace,
    facts: ResourceFacts,
    candidate: Candidate,
    decision: PatchDecision,
    forbid: tuple[str, ...],
    repair: RepairFn,
    max_attempts: int,
) -> Validation:
    v = Validation(candidate=candidate, decision=decision)
    resource = facts.resource
    assert resource.tf_file is not None
    # as bytes: `read_text` would turn Windows line endings into a change of every line
    original = (ctx.estate_dir / resource.tf_file).read_bytes().decode("utf-8")

    def ledger_commands(start: int, attempt: int) -> None:
        for cmd in ws.history[start:]:
            ctx.ledger.append(
                state=ctx.state,
                kind="tool_call",
                agent="validator",
                tool=f"tofu.{cmd.args[0]}",
                duration_ms=cmd.duration_ms,
                attempt=attempt,
                detail={"candidate_id": candidate.candidate_id, "exit_code": cmd.exit_code},
            )

    if ctx.budget is not None:
        ctx.budget.check()
    start = len(ws.history)
    before = ws.baseline()[1]  # of the code without a fix; it is planned once for all of them
    ledger_commands(start, 1)
    v.error = _edits_only_it(ctx.estate_dir, resource, decision.template)
    if not v.error:
        v.error, more = _guarded(ctx, resource, decision.template, before)
        forbid = (*forbid, *more)
    if v.error:
        ctx.ledger.append(
            state=ctx.state,
            kind="fallback",
            agent="validator",
            detail={"candidate_id": candidate.candidate_id, "reason": v.error},
        )
        return v
    inject = "bad-param" in ctx.inject and candidate.intervention == "graviton"
    for attempt in range(1, max_attempts + 1):
        if ctx.budget is not None:
            ctx.budget.check()
        try:
            files = patches.render(
                decision.template,
                resource,
                original,
                decision.params,
                forbid=forbid,
                inject_bad_param=inject and attempt == 1,
            )
        except (patches.PatchError, KeyError, ValueError) as exc:
            v.error = f"render failed: {exc}"
            break
        start = len(ws.history)
        result, plan = ws.check_json(files, attempt=attempt)
        ledger_commands(start, attempt)
        v.attempts.append(result)
        event = ctx.ledger.append(
            state=ctx.state,
            kind="decision",
            agent="validator",
            attempt=attempt,
            payload={"decision": decision.model_dump(), "plan": result.model_dump()},
            detail={
                "candidate_id": candidate.candidate_id,
                "plan_ok": result.ok,
                "command": result.command,
            },
        )
        v.event_ids.append(event.seq)
        if result.ok and not _has_effect(before, plan, resource, decision):
            v.error = "the plan does not show the effect of the fix"
            break
        if result.ok:
            v.ok = True
            v.decision = decision
            v.files = files
            v.base = {resource.tf_file: delivery.git_blob(original.encode("utf-8"))}
            v.addresses = [r.tf_address or "" for r in _edited(resource, decision.template)]
            v.diff = unified_diff(resource.tf_file, original, files[resource.tf_file])
            break
        if ctx.budget is not None:
            ctx.budget.charge_repair()
        if attempt == max_attempts:
            v.error = f"plan failed after {attempt} attempts"
            break
        nxt = repair(candidate, decision, result, attempt + 1)
        if nxt is None:
            v.error = "no repair available"
            break
        errors = patches.validate_params(candidate, nxt)
        if errors:
            ctx.ledger.append(
                state=ctx.state,
                kind="fallback",
                agent="validator",
                detail={"candidate_id": candidate.candidate_id, "reason": "; ".join(errors)[:300]},
            )
            nxt = offline_repair(candidate, decision, result, attempt + 1)
            if nxt is None:
                v.error = "no valid repair"
                break
        decision = nxt
    if not v.ok and v.error is None:
        v.error = "validation failed"
    return v


def draft(
    candidate: Candidate,
    validation: Validation,
    title: str,
    body_md: str,
    origin: DataOrigin,
    directory: str = "",
    figure: tuple[float, int] | None = None,
    measured_from: datetime | None = None,
) -> PullRequestDraft:
    """`directory`: of the code in its repository. `figure`: (kg saved a year, its event).
    `measured_from`: the first hour of the loads that it is based on."""
    return PullRequestDraft(
        candidate_id=candidate.candidate_id,
        branch=delivery.branch(
            directory,
            candidate.resource_id,
            candidate.intervention,
            validation.addresses[0] if validation.addresses else "",
        ),
        title=title,
        body_md=body_md,
        files=validation.files,
        labels=[
            "emissiongate",
            f"eg/{candidate.intervention}",
            *(["synthetic"] if origin == "synthetic" else []),
        ],
        status="drafted" if validation.ok else "escalated",
        base=validation.base,
        addresses=validation.addresses,
        measured_from=measured_from,
        kg_co2e_saved_yr=figure[0] if figure and validation.ok else None,
        ledger_event_id=figure[1] if figure and validation.ok else None,
    )
