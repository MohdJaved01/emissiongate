"""PR gate (GATE.md, ADR-0015): carbon delta of one pull request, before merge. No LLM in CI.

The gate informs; humans decide (AGENTS.md invariant 14). It plans the target branch and what
merging gives (ADR-0066) offline, or reads plans the customer's own plan job made (`PlanFiles`,
ADR-0031), projects energy per changed resource, posts one sticky comment with validated
suggestions, and fails the job only at `policy.yaml -> gate.ack_kg_co2e_yr` unless a
human added the acknowledgement label with a reason for the current head commit. It never pushes,
approves or merges. A GitHub error never changes the job result; it is ledgered and the comment
stays in the job log.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import Any

from emissiongate.agents import diff_collector, reporter
from emissiongate.agents.diff_collector import PlanView, Unit
from emissiongate.config import Settings, UntrustedInput, check_trusted
from emissiongate.contracts import (
    DataOrigin,
    Fact,
    GateEvaluation,
    GatePrediction,
    GateResult,
    GateSuggestion,
    Load,
    NodeGroup,
    NotEvaluated,
    PlanResult,
    PlanSource,
    PredictedMachine,
    Projection,
    ProjectResult,
    Refused,
    Resource,
    ResourceChange,
    RunInputs,
    SavingFact,
    Side,
    SourceBlock,
    in_project,
)
from emissiongate.core import (
    approval,
    figures,
    hclparse,
    locate,
    patches,
    planjson,
    projects,
    safety,
    targets,
)
from emissiongate.core import prices as price_file
from emissiongate.core import projection as pj
from emissiongate.core.consumer import ConfigError
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.judge import accepted, judge
from emissiongate.core.ledger import Ledger
from emissiongate.core.methodology import METHODOLOGY_VERSION
from emissiongate.core.policy import Policy
from emissiongate.core.prices import Prices
from emissiongate.core.projects import Project
from emissiongate.core.regions import REGION_TIME_ZONES
from emissiongate.core.utilisation import summarise
from emissiongate.core.verdict import conclusion
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.acceptance import accept
from emissiongate.orchestrator.budget import Budget, BudgetExceeded
from emissiongate.orchestrator.configuration import trusted_settings, unread
from emissiongate.orchestrator.evidence import About
from emissiongate.orchestrator.local import Local
from emissiongate.orchestrator.measure import Tracker
from emissiongate.tools import gitrefs, metrics, tf
from emissiongate.tools.scm import Scm, ScmError

STATE = "EVALUATING"
SHA = re.compile(r"[0-9a-f]{40}")
PLAN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,99}")  # shown in the comment
MAX_PLANS = 200
NOT_MERGED = "it is not known what merging this gives: {}"
WORKERS = 4  # plans at the same time (ADR-0062). Each needs a processor, and memory for a provider.
MAX_CHECKS = 12  # suggestions planned in one run, about 7 seconds each
TELEMETRY_ID = re.compile(r"[A-Za-z0-9_-]{1,255}")  # names a file: never a path


@dataclass(frozen=True)
class PlanFiles:
    """Plans made by the customer's plan job: one against real state, or one per side (ADR-0031)."""

    plan: Path | None = None
    base: Path | None = None
    head: Path | None = None

    def __post_init__(self) -> None:
        given = [self.plan is not None, self.base is not None, self.head is not None]
        if given not in ([True, False, False], [False, True, True]):
            raise ValueError("give one plan file, or one for the base and one for the head")

    @property
    def source(self) -> PlanSource:
        return "plan-json" if self.plan else "plan-pair"

    def each(self) -> list[tuple[str, PlanFiles]]:
        """(project, its plans). A directory has a `.json` file for each project, with its name."""
        given = self.files()
        if not any(path.is_dir() for _, path in given):
            return [("", self)]
        if not all(path.is_dir() for _, path in given):
            raise planjson.PlanError("one is a directory and the other is a file")
        inside = [sorted(path.iterdir()) for _, path in given]
        for f in (f for files in inside for f in files):
            if f.suffix != ".json" or not f.is_file():  # it may be a plan, under a wrong name
                raise planjson.PlanError(f"{f.name[:100]!r} in the directory is not a .json file")
        named = [{f.stem: f for f in files} for files in inside]
        names = sorted(named[0])
        if not names or any(sorted(n) != names for n in named):
            raise planjson.PlanError(
                "the directory has no .json file"
                if not any(named)
                else "the two directories do not have a plan for the same projects"
            )
        wrong = [n for n in names if not PLAN_NAME.fullmatch(n)]
        if wrong or len(names) > MAX_PLANS:
            raise planjson.PlanError(
                f"a file name is not a usable project name: {wrong[0][:100]!r}"
                if wrong
                else f"there are more than {MAX_PLANS} plans"
            )
        sides = ("plan",) if self.plan else ("base", "head")
        return [
            (n, PlanFiles(**{side: found[n] for side, found in zip(sides, named, strict=True)}))
            for n in names
        ]

    def files(self) -> list[tuple[str, Path]]:
        sides = (("plan", self.plan), ("base", self.base), ("head", self.head))
        return [(side, path) for side, path in sides if path is not None]

    def untrusted(self, checkout: Path | None) -> list[str]:
        """Plan files a pull request could have committed (THREAT_MODEL B2): in its checkout, or in
        any other git working tree."""
        found = []
        for side, path in self.files():
            real = path.resolve()
            inside = checkout is not None and real.is_relative_to(checkout.resolve())
            if inside or any((place / ".git").exists() for place in (real, *real.parents)):
                found.append(f"{side} plan ({path}) is inside a checkout; write it outside of one")
        return found


@dataclass
class GateRun:
    result: GateResult
    comment: str | None
    run_dir: Path
    exit_code: int
    url: str | None = None
    notes: list[str] = field(default_factory=list)
    failing: bool = False  # whether the check on a pull request would fail


@dataclass
class Option:
    """A suggestion with its figure, before it is known whether it plans."""

    project: Project
    template: str
    params: dict[str, str]
    target: Resource  # what the edit is made on: its file is below the project's directory
    file: str  # the same file, from the top directory
    text: str
    state: pj.UnitState  # what the edit must lead to
    head: PlanView
    basis: str
    fact: SavingFact
    saving: tuple[float, float, float, float | None, float | None]


@dataclass
class Outcome:
    """What one project of a pull request gives (GATE §3c). `reason`: why it was not evaluated."""

    project: Project = field(default_factory=Project)
    changes: list[ResourceChange] = field(default_factory=list)
    projections: list[Projection] = field(default_factory=list)
    options: list[Option] = field(default_factory=list)
    machines: list[PredictedMachine] = field(default_factory=list)  # to compare after deploy
    reason: str | None = None
    code: NotEvaluated | None = None  # the same, for programs
    nothing: bool = False  # nothing changed at all, and nothing could have changed unseen


@dataclass
class _Ctx:
    ledger: Ledger
    budget: Budget
    policy: Policy
    factors: Factors
    prices: Prices | None
    now: datetime
    notes: list[str] = field(default_factory=list)
    head_files: dict[str, str | None] = field(default_factory=dict)  # the code, by path
    base_files: dict[str, str | None] = field(default_factory=dict)
    moved: set[str] = field(default_factory=set)  # files that merging makes unlike the branch's
    origin: DataOrigin | None = None  # what the workflow declares
    links: dict[str, str | None] = field(default_factory=dict)  # entries that were not exported
    left_out: bool = False  # whether a note says that something was not evaluated
    unseen: str | None = None  # changed code of no project, where that is more than a note
    sources: dict[str, list[SourceBlock]] = field(default_factory=dict)
    suppressions: dict = field(default_factory=dict)
    config_sources: dict[str, str] = field(default_factory=dict)
    facts: list[Fact] = field(default_factory=list)  # what the figures were made from
    savings: list[SavingFact] = field(default_factory=list)
    # Telemetry and suggestions find a resource by its name. In several projects the same name can
    # be two resources, and one file can be the code of several.
    alone: bool = True
    shared: frozenset[str] = frozenset()

    def note(self, project: Project, text: str) -> None:
        self.notes.append(f"{project.name}: {text}" if project.name else text)


def _side(u: Unit | None) -> Side | None:
    """What a figure needs to know of a resource: never its tags, or anything else of the plan."""
    if u is None:
        return None
    nodes = u.nodes
    return Side(
        region=u.region or "",
        instance_type=u.instance_type,
        count=u.count,
        copies=u.copies,
        hours_per_year=u.hours_per_year,
        nodes=[NodeGroup(role=g.role, options=list(g.options)) for g in nodes],
        storage_gb=u.storage_gb,
        storage_type=u.storage_type,
    )


def _of(state: pj.UnitState) -> Side:
    return Side(
        region=state.region,
        instance_type=state.instance_type,
        count=state.count,
        copies=state.copies,
        hours_per_year=state.hours_per_year,
    )


def _as_group(side: Side | None, role: str) -> Side | None:
    """A resource that runs one type, beside its other side that runs a mix."""
    if side is None or side.nodes or not side.instance_type:
        return side
    one = NodeGroup(role=role, options=[(side.instance_type, side.count)])
    return side.model_copy(update={"nodes": [one]})


def _short(side: str, error: str) -> str:
    """First OpenTofu `Error:` lines, for the comment (the full tail is in the ledger)."""
    errors = [ln.strip() for ln in error.splitlines() if ln.strip().startswith("Error:")]
    first = next((ln.strip() for ln in error.splitlines() if ln.strip()), "")
    detail = "; ".join(dict.fromkeys(errors)) or first
    return f"the {side} configuration does not plan ({detail[:300]})"


def _screen_text(path: Path) -> str | None:
    """A file's text for the safety screen: strict UTF-8 (what OpenTofu reads), else None."""
    if path.stat().st_size > hclparse.MAX_CHARS * 4:
        return None
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None


def _texts(where: Path, tree: gitrefs.ExportedTree) -> dict[str, str | None]:
    """The files of a commit. One with configuration that was not exported is there without its
    text, so that its directory counts as one that cannot be read."""
    out: dict[str, str | None] = {f: _screen_text(where / f) for f in tree.files}
    return out | {r.path: None for r in tree.refused if r.path and r.path.endswith(safety.CONFIG)}


def _concerns(refused: gitrefs.Refused, dirs: frozenset[str], project: Project) -> bool:
    """Whether a tree entry that was not exported is in, or in place of, what a project uses."""
    path = refused.path
    if path is None:  # its name is not text, so nothing is known of its place
        return True
    return any(not d or path == d or f"{path}/".startswith(f"{d}/") for d in dirs) or any(
        f"{x}/".startswith(f"{path}/") for x in (*dirs, *project.var_files)
    )


def _left_out(selection: projects.Selection) -> list[str]:
    """What the comment says of changes that belong to no project, and of the list itself."""
    out = []
    if n := len(selection.orphans):
        some = ", ".join(selection.orphans[:3]) + (", ..." if n > 3 else "")
        out.append(f"no project uses {n} of the changed files ({some})")
    if n := len(selection.absent):
        some = ", ".join(selection.absent[:3]) + (", ..." if n > 3 else "")
        out.append(f"{n} listed project{'s have' if n > 1 else ' has'} no configuration ({some})")
    return out


def _unseen(s: Settings, selection: projects.Selection) -> str | None:
    """Why changes that belong to no project leave the pull request not evaluated, or None: a
    repository's list of projects may leave code out. Not below an organisation's file, whose rules
    the list would switch off (ADR-0047)."""
    if s.projects and not (selection.orphans and s.org_config is not None):
        return None
    what = "; ".join(_left_out(selection))
    return f"{what}; list the projects in .emissiongate/config.yml" if what else None


def _ledger_history(c: _Ctx, ws: tf.Workspace, start: int, agent: str, **detail: object) -> int:
    for cmd in ws.history[start:]:
        c.ledger.append(
            state=STATE,
            kind="tool_call",
            agent=agent,
            tool=f"tofu.{cmd.args[0]}",
            duration_ms=cmd.duration_ms,
            detail={"exit_code": cmd.exit_code, **detail},  # type: ignore[dict-item]
        )
    return len(ws.history)


def _telemetry_id(unit: Unit) -> str | None:
    rid = unit.name.replace("_", "-")
    return rid if unit.in_root and TELEMETRY_ID.fullmatch(rid) else None


def _machine(unit: Unit) -> PredictedMachine | None:
    """What was predicted, for `emissiongate calibrate`: only what telemetry can be found for."""
    state, rid = figures.state(_side(unit)), _telemetry_id(unit)
    if state is None or rid is None:
        return None
    return PredictedMachine(
        address=unit.address,
        instance_type=state.instance_type,
        count=state.count,
        copies=state.copies,
        region=state.region,
        hours_per_year=state.hours_per_year,
        telemetry=rid,
    )


def _unfit(c: _Ctx, tel: dict, types: set[str | None]) -> str | None:
    """Why a series that is well formed does not say how busy this resource is now."""
    gpus = (t for t in types if t and c.factors.has_instance(t))
    if tel["cpu"] is None:
        return None
    if tel["gpu"] is None and any(c.factors.instance(t).value.gpu_count for t in gpus):
        return "has no gpu series, and the type has a GPU"
    end = tel["start"] + timedelta(hours=len(tel["cpu"]))
    days = int(c.policy.thresholds["lookback_days"])
    if not tel["synthetic"] and end < c.now - timedelta(days=days):  # the demo's clock is made up
        return f"ends on {end:%Y-%m-%d}, more than {days} days ago"
    return None


def _observed(c: _Ctx, data_dir: Path, unit: Unit, types: set[str | None]) -> pj.Observed | None:
    """Telemetry is found by name, so only for a resource whose name says which one it is."""
    name, rid = unit.name, _telemetry_id(unit)
    if rid is None:
        return None
    tel, problem = None, None
    try:
        tel = metrics.load(data_dir / "metrics", rid, synthetic_only=False)
        if tel and c.origin and tel["synthetic"] is not (c.origin == "synthetic"):
            is_what = "synthetic" if tel["synthetic"] else "not synthetic"
            tel, problem = None, f"{rid}.json says it is {is_what}, the workflow says {c.origin}"
        elif tel and (why := _unfit(c, tel, types)):
            tel, problem = None, f"{rid}.json {why}"
    except metrics.MetricsError as exc:
        problem = str(exc)
    file = data_dir / "metrics" / f"{rid}.json"
    c.ledger.append(
        state=STATE,
        kind="tool_call",
        agent="diff_collector",
        tool="metrics.load",
        detail={
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None,
            "resource_id": rid,
            "found": tel is not None or problem is not None,
            "problem": problem,
        },
    )
    if problem:
        c.notes.append(f"measured load not used, so it is assumed: {problem}")
    if tel is None or tel.get("cpu") is None:
        return None
    th = c.policy.thresholds
    util = summarise(
        name,
        tel["start"],
        tel["running"],
        tel["cpu"],
        tel.get("gpu"),
        tel.get("requests"),
        th["lookback_days"],
        th["min_datapoints"],
        th["idle_cpu_p95"],
    )
    if not util.sufficient or util.cpu_avg is None:
        return None
    return pj.Observed(util.cpu_avg, util.gpu_avg, util.cpu_p95)


def _prices(data_dir: Path, ledger: Ledger) -> tuple[Prices | None, str | None]:
    """(prices, what is wrong with them). The customer's file comes before the demo's. One that
    cannot be used leaves the cost unknown and says so; carbon does not depend on it (ADR-0029)."""
    own, demo = data_dir / price_file.FILE, data_dir / price_file.SYNTHETIC_FILE
    path = next((p for p in (own, demo) if p.exists()), None)
    prices, problem, data = None, None, b""
    if path is not None:
        try:
            data = path.read_bytes()
            prices = price_file.parse(json.loads(data), is_synthetic=path == demo)
        except (OSError, ValueError, RecursionError) as exc:
            problem = f"{path.name} cannot be used, so the cost is unknown ({str(exc)[:200]})"
    ledger.append(
        state=STATE,
        kind="tool_call",
        agent="diff_collector",
        tool="prices.load",
        detail={
            "found": path is not None,
            "sha256": hashlib.sha256(data).hexdigest() if data else None,
            "source": prices.source if prices else None,
            "as_of": prices.as_of if prices else None,
            "problem": problem,
        },
    )
    return prices, problem


def _solve_u(factors: Factors, state: pj.UnitState, kg_target: float, u_gpu: float | None) -> float:
    """Recover the head utilisation the projection used (energy is linear in u)."""
    e0 = pj.energy_kg(factors, state, 0.0, u_gpu).kg
    e1 = pj.energy_kg(factors, state, 1.0, u_gpu).kg
    if e1 == e0:
        return 0.0
    return max(0.0, min(1.0, (kg_target - e0) / (e1 - e0)))


def record_usage(ledger: Ledger, scm: Scm, state: str) -> None:
    """How often the platform was asked, and how long its limits made the run wait (ADR-0060)."""
    detail = {k: round(v, 1) for k, v in scm.usage.items()}
    ledger.append(
        state=state, kind="decision", agent="reporter", tool=f"{scm.kind}.usage", detail=detail
    )


def upsert(ledger: Ledger, scm: Scm, pr: int, comment: str, state: str) -> str | None:
    """The one sticky comment; an API error is ledgered and the comment stays in the job log."""
    try:
        url = scm.upsert_comment(pr, comment)
    except ScmError as exc:
        ledger.append(
            state=state,
            kind="fallback",
            agent="reporter",
            tool=f"{scm.kind}.upsert_comment",
            detail={"reason": str(exc)[:300], "code": exc.code, "comment_in_job_log": True},
        )
        return None
    ledger.append(
        state=state,
        kind="tool_call",
        agent="reporter",
        tool=f"{scm.kind}.upsert_comment",
        detail={"pr": pr},
    )
    return url


def _own_template(unit: Unit, head: dict[str, Unit], files: Mapping[str, str | None]) -> str | None:
    """The launch template that `rightsize` and `graviton` may edit: the root module's that the
    group uses, if nothing else does. Otherwise the edit changes something else too, whose tags may
    protect it and whose carbon the suggestion does not count. The plan does not resolve every use
    (`mixed_instances_policy`, a fleet, a node group), so the code is asked as well."""
    mine = [p for p in unit.parts if p[1].startswith(f"{locate.TEMPLATE}.")]
    if len(mine) != 1 or mine[0][0]:
        return None
    if [u.group for u in head.values() if mine[0] in u.parts] != [unit.group]:
        return None
    for u in head.values():  # in another module, whose code is not read below: by the plan
        known = any(short.startswith(f"{locate.TEMPLATE}.") for _, short in u.parts)
        if u.module and u.tf_type == unit.tf_type and not known:
            return None
    name = mine[0][1].removeprefix(f"{locate.TEMPLATE}.")
    users = locate.template_users(files, name)
    return name if users == {f"resource.{unit.tf_type}.{unit.name}"} else None


def _does_what_it_says(after: PlanView, head: PlanView, address: str, state: pj.UnitState) -> bool:
    """Whether the plan of a suggestion gives the group the state its figure is for, and changes
    nothing else that has a figure. An override file or a second use of a value would show here."""
    unit = diff_collector.only_change(head, after, address)
    return (
        unit is not None
        and not unit.missing
        and (unit.instance_type, unit.count, unit.region)
        == (state.instance_type, state.count, state.region)
        and abs(unit.hours_per_year - state.hours_per_year) < 0.5
    )


def _limited_note(limited: list[tuple[str, list[str]]]) -> str:
    """One line however many resources there are: GitHub refuses a comment that is too long."""
    why = sorted({b for _, blocked in limited for b in blocked})
    where = [address[:200] for address, _ in limited[:3]]
    return (
        f"policy limits the suggestions for {len(limited)} resource{'s' * (len(limited) > 1)} "
        f"({', '.join(b[:40] for b in why[:4])}{', ...' if len(why) > 4 else ''}): "
        f"{', '.join(where)}{', ...' if len(limited) > 3 else ''}"
    )


class Gate:
    def __init__(
        self,
        settings: Settings,
        estate_dir: Path | None,
        base: str,
        head: str,
        pr: int = 0,
        repo: str = "",
        scm: Scm | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        config_from_base: bool = False,
        plans: PlanFiles | None = None,
        local: Local | None = None,
    ) -> None:
        if estate_dir is None and (plans is None or config_from_base or settings.ci):
            raise ValueError("a checkout is needed, except to read a plan file outside CI")
        self.s = settings
        self.estate_dir = estate_dir
        self.base_ref, self.head_ref = base, head
        self.pr, self.repo, self.scm, self.clock = pr, repo, scm, clock
        self.config_from_base = config_from_base
        self.plans = plans
        self.local = local

    def _trusted_settings(
        self, tmp: Path, ledger: Ledger
    ) -> tuple[Settings, Policy, dict[str, str]]:
        repo = self.estate_dir if self.config_from_base else None
        try:
            return trusted_settings(self.s, repo, self.base_ref, tmp, ledger, STATE)
        except ConfigError as exc:
            ledger.append(
                state="REFUSED",
                kind="error",
                payload={"problem": str(exc)},
                detail={"configuration_refused": True},
            )
            self._seal(ledger, "refused", code="configuration_refused")
            raise

    def _seal(
        self,
        ledger: Ledger,
        status: str,
        factors: Factors | None = None,
        head_sha: str = "",
        code: NotEvaluated | Refused | None = None,
    ) -> None:
        about = About(status, self.repo or "local", self.pr, head_sha, code)
        evidence.seal(ledger, "evaluate", self.s, self.clock(), about, factors)

    def run(self) -> GateRun:
        with tempfile.TemporaryDirectory(prefix="eg-gate-") as tmp:
            return self._run(Path(tmp))

    def _open_ledger(self, run_id: str) -> tuple[Path, Ledger]:
        """The run's ledger, opened before anything else so a refusal is recorded too.

        In CI a configured path inside the PR's checkout refuses the run (THREAT_MODEL B2). The
        refusal is ledgered unless the runs directory itself is the untrusted path, in which case
        nothing is written there at all.
        """
        untrusted: list[str] = []
        if self.s.ci and self.estate_dir is not None:
            untrusted = check_trusted(self.s, self.estate_dir)
            untrusted += self.plans.untrusted(self.estate_dir) if self.plans else []
        if any(u.startswith("runs_dir ") for u in untrusted):
            raise UntrustedInput("; ".join(untrusted))
        run_dir = self.s.runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        ledger = Ledger(run_dir / "ledger.sqlite", run_id, self.clock)
        if untrusted:
            ledger.append(
                state="REFUSED",
                kind="error",
                payload={"untrusted_inputs": untrusted},
                detail={"untrusted_inputs": len(untrusted), "ci": True},
            )
            self._seal(ledger, "refused", code="untrusted_input")
            raise UntrustedInput("; ".join(untrusted))
        return run_dir, ledger

    def _run(self, tmp: Path) -> GateRun:
        started = self.clock()
        t0 = time.monotonic()
        run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-gate-pr{self.pr}"
        run_dir, ledger = self._open_ledger(run_id)
        s, policy, config_sources = self._trusted_settings(tmp, ledger)
        tracker = Tracker(s.country_iso)
        tracker.start()
        prices, price_problem = _prices(s.data_dir, ledger)
        c = _Ctx(
            ledger=ledger,
            budget=Budget(policy.ceilings),
            policy=policy,
            factors=Factors.load(s.factors_dir / FACTORS_FILE),
            prices=prices,
            origin=s.data_origin,
            now=started,
            suppressions=s.suppressions(),
            config_sources=config_sources,
        )
        c.notes += s.outdated
        if price_problem:
            c.notes.append(price_problem)
        if self.estate_dir is not None and not self.config_from_base:
            note = unread(self.estate_dir, self.base_ref, ledger, STATE)
            c.notes += [note] if note else []
        # In CI the tofu data directory is per run and outside the checkout (THREAT_MODEL B2, B3).
        # A local run keeps it, in the user's own folder: installing the provider is slow.
        per_run = s.ci and self.local is None
        tofu_data = tmp / "tofu-data" if per_run else s.cwd / ".eg-cache" / "tofu-data"
        cfg = tf.TofuConfig(
            bin=s.tofu_bin, plugin_dir=s.tofu_plugin_dir, data_dir=tofu_data, sandbox=True
        )
        c.ledger.append(
            state=STATE,
            kind="transition",
            detail={
                "pr": self.pr,
                "repo": self.repo,
                "base": self.base_ref,
                "head": self.head_ref,
                "ci": s.ci,
                "policy_source": config_sources["policy"],
                "suppressions_source": config_sources["suppressions"],
                "suppressions_expired": len(policy.expired(started.date())),
                "data_origin": s.data_origin or "not declared",
                "plan_source": self.plans.source if self.plans else "sandbox",
            },
        )
        if self.local is not None:
            c.ledger.append(
                state=STATE,
                kind="tool_call",
                agent="diff_collector",
                tool="git.compare_local",
                detail={
                    "branch": self.local.branch,
                    "changed": len(self.local.changed),
                    "uncommitted": len(self.local.uncommitted),
                },
            )
        if self.plans is not None:
            shas = [self._commit(c, side, r) for side, r in self._refs()]
            finish = self._finisher(c, run_dir, tracker, t0, started, *shas)
            return self._from_plans(c, s, self.plans, finish)

        assert self.estate_dir is not None  # checked in __init__
        base_dir, head_dir = tmp / "base", tmp / "head"
        try:
            merged = self._merged(c, tmp / "merged")
        except gitrefs.GitError as exc:
            shas = [self._commit(c, side, r) for side, r in self._refs()]
            finish = self._finisher(c, run_dir, tracker, t0, started, *shas)
            return finish([], reason=NOT_MERGED.format(exc), code="not_mergeable")
        base_tree = gitrefs.export_tree(self.estate_dir, self.base_ref, base_dir)
        head_tree = gitrefs.export_tree(self.estate_dir, merged, head_dir)
        base_sha, head_sha = base_tree.sha, gitrefs.rev_parse(self.estate_dir, self.head_ref)
        for side, tree in (("base", base_tree), ("head", head_tree)):
            c.ledger.append(
                state=STATE,
                kind="tool_call",
                agent="diff_collector",
                tool="git.export_tree",
                detail={"side": side, "sha": tree.sha, "files": len(tree.files)},
            )
        finish = self._finisher(c, run_dir, tracker, t0, started, base_sha, head_sha)

        texts = {
            side: _texts(d, tree)
            for side, d, tree in (("base", base_dir, base_tree), ("head", head_dir, head_tree))
        }
        c.head_files = texts["head"]
        names = gitrefs.changed(self.estate_dir, base_sha, merged)
        c.links = {r.path: r.target for t in (base_tree, head_tree) for r in t.refused if r.path}
        selection = projects.select(s.projects, texts["base"], texts["head"], names, c.links)
        c.alone, c.shared = selection.known == 1, selection.shared
        c.ledger.append(
            state=STATE,
            kind="decision",
            agent="diff_collector",
            payload={
                "projects": [p.name or "." for p in selection.projects],
                "files_of_none": list(selection.orphans),
            },
            detail={
                "configured": len(s.projects),
                "known": selection.known,
                "changed": len(selection.projects),
                "files_of_none": len(selection.orphans),
            },
        )
        trees = {"base": (base_dir, base_tree), "head": (head_dir, head_tree)}
        if len(selection.projects) > MAX_PLANS:
            return finish(
                [], reason=f"it changes more than {MAX_PLANS} projects", code="too_many_projects"
            )
        workers = min(WORKERS, os.cpu_count() or 1) if per_run else 1
        outcomes = []
        for some in batched(selection.projects, workers):
            outcomes += self._planned(c, s, cfg, some, texts, trees, workers)
        reason = _unseen(s, selection)
        if not reason:
            c.notes += _left_out(selection)
        suggestions = self._checked(c, cfg, outcomes, trees["head"][0], texts["head"])
        return finish(
            outcomes, suggestions, reason, "unlisted_change", told=bool(selection.orphans)
        )

    def _planned(
        self,
        c: _Ctx,
        s: Settings,
        cfg: tf.TofuConfig,
        some: Sequence[Project],
        texts: dict[str, dict[str, str | None]],
        trees: dict[str, tuple[Path, gitrefs.ExportedTree]],
        workers: int,
    ) -> list[Outcome]:
        """Some projects, planned offline from the base's code and from the pull request's. Only
        OpenTofu runs at the same time: the ledger is written here, in the order of the projects."""

        def plan(ws: tf.Workspace) -> tuple[PlanResult, dict | None]:
            c.budget.check()
            return ws.plan_json()

        with ExitStack() as stack, ThreadPoolExecutor(workers) as pool:
            ready = [self._ready(c, cfg, p, texts, trees, stack, workers > 1) for p in some]
            plans = [
                x
                if isinstance(x, Outcome)
                else {k: (w, pool.submit(plan, w)) for k, w in x.items()}
                for x in ready
            ]
            # All that ran is recorded before any of it is read: reading can fail.
            wait([job for x in plans if isinstance(x, dict) for _, job in x.values()])
            for p, x in zip(some, plans, strict=True):
                named = {"project": p.name} if p.name else {}
                for side, (ws, _) in x.items() if isinstance(x, dict) else ():
                    _ledger_history(c, ws, 0, "diff_collector", side=side, **named)
            return [
                x if isinstance(x, Outcome) else self._read_plans(c, s, p, texts, x)
                for p, x in zip(some, plans, strict=True)
            ]

    def _workspace(
        self, cfg: tf.TofuConfig, where: Path, project: Project, own_data: bool
    ) -> tf.Workspace:
        """`own_data`: with a data directory of its own. It holds the list of modules, so two plans
        at the same time must not share one."""
        ws = tf.Workspace(cfg, where, project.dir, project.workspace, project.var_files)
        if own_data:
            ws.cfg = replace(cfg, data_dir=ws.home / "tofu-data")
        return ws

    def _ready(
        self,
        c: _Ctx,
        cfg: tf.TofuConfig,
        project: Project,
        texts: dict[str, dict[str, str | None]],
        trees: dict[str, tuple[Path, gitrefs.ExportedTree]],
        stack: ExitStack,
        own_data: bool,
    ) -> Outcome | dict[str, tf.Workspace]:
        """A workspace for each side that has the project; an outcome if it must not be planned."""

        def refuse(code: NotEvaluated, reason: str) -> Outcome:
            return Outcome(project, reason=reason, code=code)

        # Refused tree entries (symlinks, submodules) and every file OpenTofu loads, in every
        # directory the project uses, go through the screen (THREAT_MODEL B1). The other files are
        # passed too, as the templates `templatefile()` may read.
        named = {"project": project.name} if project.name else {}
        sides, unsafe = [], []
        for side in ("base", "head"):
            files, (_, tree) = texts[side], trees[side]
            found = projects.folders(files)
            dirs = projects.used(project.dir, found)
            # First: a project that became a symlink or a submodule is not a project removed.
            refused = [f"{side}/{p}" for p in tree.refused if _concerns(p, dirs, project)]
            unsafe += refused
            if project.dir not in found:  # the pull request adds or removes the whole project
                continue
            sides.append(side)
            wrong = safety.problems(files, project.dir, dirs, project.var_files)
            unsafe += [f"{side}/{p}" for p in wrong]
        try:
            c.budget.check()  # each project copies the code and plans twice
        except BudgetExceeded as exc:
            return refuse("ceiling", f"ceiling {exc.ceiling}")
        if not sides and not unsafe:
            where = project.dir or "the top directory"
            return refuse("no_configuration", f"there is no configuration in {where}")
        if unsafe:
            c.ledger.append(
                state=STATE,
                kind="decision",
                agent="diff_collector",
                payload={"problems": unsafe},
                detail={"not_planned": True, "problems": len(unsafe), **named},
            )
            why = "configuration not planned for safety: " + "; ".join(unsafe[:3])
            return refuse("unsafe_configuration", why)

        spaces = {
            side: stack.enter_context(self._workspace(cfg, trees[side][0], project, own_data))
            for side in sides
        }
        # The provider settings are the gate's, not the PR's (sandboxed planning, ADR-0024).
        for side, ws in spaces.items():
            try:
                override = safety.offline_override(texts[side], project.dir)
                ws.add_file(safety.OVERRIDE_FILE, override)
            except (ValueError, tf.TofuError) as exc:  # fails closed, recorded (ADR-0022)
                c.ledger.append(
                    state=STATE,
                    kind="error",
                    agent="diff_collector",
                    payload={"side": side, "error": str(exc)},
                    detail={"side": side, "offline_override_failed": True, **named},
                )
                why = f"the {side} configuration cannot be planned offline"
                return refuse("unsafe_configuration", why)
            c.ledger.append(
                state=STATE,
                kind="tool_call",
                agent="diff_collector",
                tool="tofu.offline_override",
                detail={
                    "side": side,
                    "providers": override.count('provider "aws"'),
                    "sha256": hashlib.sha256(override.encode("utf-8")).hexdigest(),
                    **named,
                },
            )
        return spaces

    def _read_plans(
        self,
        c: _Ctx,
        s: Settings,
        project: Project,
        texts: dict[str, dict[str, str | None]],
        plans: dict[str, tuple[tf.Workspace, Future]],
    ) -> Outcome:
        named = {"project": project.name} if project.name else {}
        failed: list[tuple[str, NotEvaluated]] = []
        found: dict[str, dict] = {}
        for side, (_, job) in plans.items():
            error, plan = "plan failed", None
            try:
                result, plan = job.result()
                error = result.stderr_tail or error
            except (tf.TofuError, OSError) as exc:
                error = str(exc)
            except BudgetExceeded as exc:
                failed.append((f"ceiling {exc.ceiling}", "ceiling"))
                continue
            if plan is None:
                c.ledger.append(
                    state=STATE,
                    kind="error",
                    agent="diff_collector",
                    payload={"side": side, "stderr_tail": error},
                    detail={"side": side, "plan_failed": True, **named},
                )
                failed.append((_short(side, error), "plan_failed"))
            else:
                found[side] = plan
        if failed:
            return Outcome(project, reason=failed[0][0], code=failed[0][1])
        views = {side: diff_collector.view(planjson.Side(())) for side in ("base", "head")}
        for side, plan in found.items():
            try:
                state = locate.with_regions(planjson.planned(plan), texts[side], project.dir)
                views[side] = diff_collector.view(state)
            except (planjson.PlanError, RecursionError) as exc:
                return self._unreadable(c, project, side, exc)
        compared = diff_collector.compare(views["base"], views["head"])

        def options(ps: list[Projection], observed: dict) -> list[Option]:
            return self._options(c, project, texts["head"], views["head"], compared, ps, observed)

        return self._quantify(
            c, s, project, compared, options if "head" in plans else None, project.dir
        )

    # ---- plans made elsewhere (ADR-0031) -----------------------------------------------------

    def _refs(self) -> tuple[tuple[str, str], tuple[str, str]]:
        return ("base", self.base_ref), ("head", self.head_ref)

    def _merged(self, c: _Ctx, objects: Path) -> gitrefs.Merged:
        """What merging the pull request gives, which is what the base is compared with. The branch
        itself lacks what others merged since it began. That would count as undone, and could hide
        an increase (THREAT_MODEL B1.10)."""
        assert self.estate_dir is not None
        call: dict[str, Any] = {"agent": "diff_collector", "tool": "git.merge_tree"}
        of = {side: ref for side, ref in self._refs()}
        try:
            of = {side: gitrefs.rev_parse(self.estate_dir, ref) for side, ref in of.items()}
            merged = gitrefs.merge(self.estate_dir, of["base"], of["head"], objects)
            c.moved = set(gitrefs.changed(self.estate_dir, of["head"], merged))
        except gitrefs.GitError as exc:
            detail = {**of, "reason": str(exc)[:200]}
            c.ledger.append(state=STATE, kind="error", detail=detail, **call)
            raise
        detail = {**of, "tree": merged.tree, "behind": merged.objects is not None}
        c.ledger.append(state=STATE, kind="tool_call", detail=detail, **call)
        return merged

    def _commit(self, c: _Ctx, side: str, ref: str) -> str:
        """The commit a plan is reported for. A full SHA is taken as given, since the checkout of a
        plan job may be shallow; a name is resolved in the checkout; "" when there is none."""
        if SHA.fullmatch(ref):
            return ref
        if self.estate_dir is None:
            return ""
        sha = gitrefs.rev_parse(self.estate_dir, ref)
        c.ledger.append(
            state=STATE,
            kind="tool_call",
            agent="diff_collector",
            tool="git.rev_parse",
            detail={"side": side, "sha": sha},
        )
        return sha

    def _read_plan(self, c: _Ctx, project: Project, side: str, path: Path) -> tuple[dict, str]:
        """The plan document and its SHA-256, ledgered. Nothing inside it is: it holds secrets."""
        if not path.is_file():
            raise planjson.PlanError("there is no such file; did the plan job write it?")
        with path.open("rb") as f:
            raw = f.read(planjson.MAX_BYTES + 1)
        doc, digest = planjson.load(raw), hashlib.sha256(raw).hexdigest()
        c.ledger.append(
            state=STATE,
            kind="tool_call",
            agent="diff_collector",
            tool="plan.read",
            detail={
                "side": side,
                "bytes": len(raw),
                "sha256": digest,
                "format_version": doc["format_version"],
                "written_by_version": doc["terraform_version"],
                "project": project.name,
            },
        )
        return doc, digest

    def _unreadable(self, c: _Ctx, project: Project, side: str, exc: Exception) -> Outcome:
        """A plan the reader refuses is not evaluated, and never a carbon verdict (ADR-0022)."""
        why = str(exc) if isinstance(exc, planjson.PlanError) else "it cannot be read"
        c.ledger.append(
            state=STATE,
            kind="error",
            agent="diff_collector",
            detail={"side": side, "plan_refused": True, "reason": why, "project": project.name},
        )
        name = "plan" if side == "plan" else f"{side} plan"
        reason = f"the {name} cannot be used: {why}"
        return Outcome(project, reason=reason, code="plan_unusable")

    def _from_plans(
        self, c: _Ctx, s: Settings, plans: PlanFiles, finish: Callable[..., GateRun]
    ) -> GateRun:
        """The plans of one project, or of several: a file for each in a directory."""
        try:
            sets = plans.each()
        except (planjson.PlanError, OSError) as exc:
            return finish([self._unreadable(c, Project(), plans.files()[0][0], exc)])
        several = bool(sets[0][0])  # a directory, also with one plan in it
        c.alone = not several
        # With a list of the projects it is known which of them need a plan: the job that makes the
        # plans may have failed for one, and the comment must not look complete then.
        need: tuple[Project, ...] = ()
        with tempfile.TemporaryDirectory(prefix="eg-merged-") as tmp:
            try:
                after = self._after(c, Path(tmp) / "objects")
            except gitrefs.GitError as exc:
                if s.projects or not isinstance(exc, gitrefs.PartOfHistory):
                    return finish([], reason=NOT_MERGED.format(exc), code="not_mergeable")
                after = self.head_ref
                c.notes.append(
                    "the checkout has only a part of the history, so the code was read from the "
                    "last commit, which can differ from what merging gives"
                )
            c.head_files = self._read_code(c, "head", after)
            if plans.base is not None or s.projects:
                c.base_files = self._read_code(c, "base", self.base_ref)
            if s.projects:
                need = self._need_plans(c, s, after)
        if not several and len(need) > 1:
            names = ", ".join(p.name for p in need[:5]) + (", ..." if len(need) > 5 else "")
            why = f"there is one plan, and {len(need)} projects changed ({names})"
            why = f"{why}; give a directory with a plan for each"
            return finish([], reason=why, code="plan_missing")
        if not several:
            listed = {"": need[0]} if need else {}
        else:
            listed = {p.stem: p for p in (*need, *s.projects)}
        digests: set[str] = set()
        # A single file does not say whose plan it is, so then the code has to.
        others = [p.dir for p in s.projects if p != listed.get("")] if not several else []
        outcomes = [
            self._from_plan(c, s, listed.get(n) or Project(name=n), n in listed, x, digests, others)
            for n, x in sets
        ]
        if several:
            given = {n for n, _ in sets}
            missing = [p for p in need if p.stem not in given]
            outcomes += [
                Outcome(p, reason="there is no plan for it", code="plan_missing") for p in missing
            ]
        return finish(outcomes, reason=c.unseen, code="unlisted_change", told=c.left_out)

    def _is_of(self, c: _Ctx, found: diff_collector.Comparison, folder: str) -> bool:
        return any(locate.declares(f, found.config, folder) for f in (c.head_files, c.base_files))

    def _after(self, c: _Ctx, objects: Path) -> str | gitrefs.Merged:
        """The code after merging, or the ref of the last commit if the checkout lacks one of the
        two. `GitError` if both are there and cannot be merged."""
        if self.estate_dir is None:
            return self.head_ref
        try:
            for ref in (self.base_ref, self.head_ref):
                gitrefs.rev_parse(self.estate_dir, ref)
        except gitrefs.GitError:
            return self.head_ref
        return self._merged(c, objects)

    def _need_plans(self, c: _Ctx, s: Settings, after: str | gitrefs.Merged) -> tuple[Project, ...]:
        """The projects that the pull request changes, in a repository that lists them."""
        assert self.estate_dir is not None  # the configuration was read from it
        try:
            names = gitrefs.changed(self.estate_dir, self.base_ref, after)
        except gitrefs.GitError:
            names = None
        if names is None or not c.base_files or not c.head_files:
            c.notes.append(
                "the commits are not in the checkout, so it is not known whether every changed "
                "project has a plan"
            )
            c.left_out = True
            return ()
        found = projects.select(s.projects, c.base_files, c.head_files, names, c.links)
        c.unseen = _unseen(s, found)
        if not c.unseen:
            c.notes += _left_out(found)
        c.left_out = bool(found.orphans)
        return found.projects

    def _from_plan(
        self,
        c: _Ctx,
        s: Settings,
        project: Project,
        listed: bool,
        plans: PlanFiles,
        digests: set[str],
        others: Sequence[str] = (),
    ) -> Outcome:
        """`others`: directories of other projects that this could be the plan of instead."""
        views, drifted = [], frozenset[str]()
        # A plan does not say which directory it is of; a project of the configuration does.
        planned = project.dir if listed else None
        for side, path in plans.files():
            try:
                c.budget.check()
                doc, digest = self._read_plan(c, project, side, path)
                if digest in digests:
                    raise planjson.PlanError(
                        "it is the same file as "
                        + ("another project's plan" if side == "plan" else "the base plan")
                    )
                digests.add(digest)
                if side == "plan":
                    sides = planjson.changes(doc)
                    after = locate.with_regions(sides.after, c.head_files, planned)
                    views = [diff_collector.view(x) for x in (sides.before, after)]
                    drifted = sides.drifted
                else:
                    code = c.head_files if side == "head" else c.base_files
                    state = locate.with_regions(planjson.planned(doc), code, planned)
                    views.append(diff_collector.view(state))
            except BudgetExceeded as exc:
                return Outcome(project, reason=f"ceiling {exc.ceiling}", code="ceiling")
            except (planjson.PlanError, OSError, RecursionError) as exc:
                return self._unreadable(c, project, side, exc)
        try:
            found = diff_collector.compare(*views)
        except RecursionError as exc:
            return self._unreadable(c, project, plans.files()[-1][0], exc)
        if listed and others:
            fits = [d for d in (project.dir, *others) if self._is_of(c, found, d)]
            if fits != [project.dir]:
                why = "it is not certain that this is its plan"
                why = f"{why}; give a directory with {project.stem}.json"
                return Outcome(project, reason=why, code="plan_missing")
        units = found.before | found.after
        moved = {units[ch.address].group for ch in found.changes if ch.carbon_relevant} & drifted
        if moved:
            c.note(
                project,
                f"{len(moved)} of these resources had also been changed outside the code; the "
                "figures include undoing that",
            )
        # A suggestion needs a plan of the suggested change (invariant 7), which only sandbox mode
        # can make. The comment says so.
        return self._quantify(c, s, project, found, None, planned)

    def _read_code(self, c: _Ctx, side: str, ref: str | gitrefs.Merged) -> dict[str, str | None]:
        """One side's files, only read: to say where a resource is written, and to confirm a region
        that is a variable. Without them, as in a shallow checkout of another commit, the check has
        no annotations and such a region is not known."""
        if self.estate_dir is None:
            return {}
        with tempfile.TemporaryDirectory(prefix="eg-head-") as tmp:
            try:
                tree = gitrefs.export_tree(self.estate_dir, ref, Path(tmp))
                files = _texts(Path(tmp), tree)
                c.links |= {r.path: r.target for r in tree.refused if r.path}
            except (gitrefs.GitError, OSError) as exc:
                c.ledger.append(
                    state=STATE,
                    kind="fallback",
                    agent="diff_collector",
                    tool="git.export_tree",
                    detail={"side": side, "reason": str(exc)[:200], "code_not_read": True},
                )
                return {}
        c.ledger.append(
            state=STATE,
            kind="tool_call",
            agent="diff_collector",
            tool="git.export_tree",
            detail={"side": side, "sha": tree.sha, "files": len(files)},
        )
        return files

    # ---- figures ------------------------------------------------------------------------------

    def _quantify(
        self,
        c: _Ctx,
        s: Settings,
        project: Project,
        found: diff_collector.Comparison,
        options: Callable[..., list[Option]] | None,
        planned: str | None,
    ) -> Outcome:
        """`planned` is the directory of the plan, if it is known."""
        changes = found.changes
        relevant = [ch for ch in changes if ch.carbon_relevant]
        nowhere = sum(not u.region for u in found.after.values())
        if nowhere:
            c.note(
                project,
                f"the region of {nowhere} resource{'s' if nowhere > 1 else ''} is not known, so a "
                "move to another region would not show here",
            )
        if not relevant:
            # Coverage stays visible: no comment only when nothing changed at all (E1), and nothing
            # could have changed unseen.
            seen = nowhere or any(ch.change != "unchanged" for ch in changes)
            return Outcome(project, changes, nothing=not seen)
        written = locate.Sources(c.head_files, found.config, planned)
        for ch in relevant:
            parts = found.after[ch.address].parts if ch.address in found.after else ()
            # The lines are those of the branch, where the annotations go.
            here = (b for b in map(written.block, dict.fromkeys(parts)) if b is not None)
            blocks = [b for b in here if b.path not in c.moved]
            if blocks:
                c.sources[in_project(project.name, ch.address)] = blocks
        facts: list[Fact] = []
        observed: dict[str, pj.Observed | None] = {}
        machines: list[PredictedMachine] = []
        for ch in relevant:
            b, h = found.before.get(ch.address), found.after.get(ch.address)
            unit = h or b
            assert unit is not None
            gaps = {*(b.missing if b else ()), *(h.missing if h else ())}
            gaps |= {"region"} if any(u is not None and not u.region for u in (b, h)) else set()
            before, after, load = _side(b), _side(h), None
            stored = unit.tf_type in diff_collector.STORAGE_TYPES
            if gaps or stored:
                pass
            elif any(u is not None and u.nodes for u in (b, h)):
                # Telemetry is of one kind of machine.
                before = _as_group(before, b.role if b else "")
                after = _as_group(after, h.role if h else "")
            else:
                sized = any(u is not None and u.several_sizes for u in (b, h))
                measured = b is not None and not sized and c.alone
                if h is not None and not sized and c.alone and (m := _machine(h)):
                    machines.append(m)
                types = {u.instance_type for u in (b, h) if u is not None}
                obs = _observed(c, s.data_dir, unit, types) if measured else None
                observed[ch.address] = obs
                if obs is not None:
                    load = Load(cpu=obs.u_cpu, gpu=obs.u_gpu, cpu_p95=obs.p95_cpu)
            facts.append(
                Fact(
                    address=ch.address,
                    project=project.name,
                    kind="storage" if stored else "compute",
                    missing=sorted(gaps),
                    before=before,
                    after=after,
                    observed=load,
                    **diff_collector.environments(b, h),  # type: ignore[arg-type]
                )
            )
        projections = [figures.figure(f, c.factors, c.policy.gate, c.prices) for f in facts]
        c.facts += facts
        found_options = options(projections, observed) if options is not None else []
        return Outcome(project, changes, projections, found_options, machines)

    # ---- suggestions -----------------------------------------------------------------------

    def _options(
        self,
        c: _Ctx,
        project: Project,
        texts: dict[str, str | None],
        view: PlanView,
        found: diff_collector.Comparison,
        projections: list[Projection],
        observed: dict[str, pj.Observed | None],
    ) -> list[Option]:
        """What could be suggested, each with its figure. Nothing is planned for it yet."""
        gate_cfg = c.policy.gate
        factors = c.factors
        head = found.after
        on_cron, off_cron = gate_cfg["assumed_schedule"]
        out: list[Option] = []
        limited: list[tuple[str, list[str]]] = []
        if project.dir in c.shared:  # the edit would change another project too
            return []
        inside = f"{project.dir}/" if project.dir else ""
        files_here = {f.removeprefix(inside): t for f, t in texts.items() if f.startswith(inside)}
        for p in sorted(projections, key=lambda x: x.kg_co2e_yr_before - x.kg_co2e_yr_after):
            if not p.quantified or p.kg_co2e_yr_after <= p.kg_co2e_yr_before:
                continue
            unit = head.get(p.address)
            if unit is None or unit.tf_type != "aws_autoscaling_group" or not unit.instance_type:
                continue
            if not unit.in_root or unit.region is None:  # an edit in a module changes all its uses
                continue
            own_file = locate.file_of(files_here, f"{unit.tf_type}.{unit.name}")
            if own_file is None:
                continue
            obs = observed.get(p.address)
            head_state = pj.UnitState(
                unit.instance_type, unit.count, unit.region, unit.hours_per_year
            )
            if obs is None:
                u_cpu = factors.assumed_cpu(unit.instance_type).value
                u_gpu: float | None = float(gate_cfg["assumed_gpu_utilisation"])
            else:
                u_gpu = obs.u_gpu
                u_cpu = _solve_u(factors, head_state, p.kg_co2e_yr_after, u_gpu)
            resource = Resource(
                resource_id=unit.name.replace("_", "-"),
                kind="ec2_asg",
                region=unit.region,
                instance_type=unit.instance_type,
                count=unit.count,
                tags=unit.tags,
                tf_file=own_file,
                tf_address=unit.address,
            )
            # The same guardrails as a sweep's pull request (invariant 6).
            tags = view.tags_of(unit)
            allowed, blocked, suppressed = self._guardrails(c, resource, tags)
            template_name = _own_template(unit, head, files_here)
            template_address = f"{locate.TEMPLATE}.{template_name}"
            template_file = template_name and locate.file_of(files_here, template_address)
            edits: list[str] = []  # what may be done to the launch template
            if template_file:  # it may be suppressed by its own name
                as_template = resource.model_copy(
                    update={"resource_id": template_name, "tf_address": template_address}
                )
                edits, more, others = self._guardrails(c, as_template, tags)
                edits = [i for i in edits if i in allowed]
                blocked = sorted({*blocked, *more})
                suppressed = sorted({*suppressed, *others})
            today = self.clock().date()
            named = (resource, *([as_template] if template_file else []))
            for old in sorted(
                {
                    (e.intervention, e.until.isoformat(), e.owner)
                    for r in named
                    for e in c.policy.expired(today, r)
                }
            ):
                what = "all suggestions" if old[0] == "*" else old[0]
                c.note(
                    project,
                    f"the suppression of {what} for {p.address} expired on {old[1]} (owner: "
                    f"{old[2]})",
                )
            if blocked or suppressed:
                c.ledger.append(
                    state=STATE,
                    kind="decision",
                    agent="strategist",
                    detail={
                        "address": p.address,
                        "guardrails": ", ".join(blocked + suppressed)[:500],
                        "allowed": ", ".join(allowed),
                    },
                )
            if blocked:
                limited.append((p.address, blocked))
            if not allowed:
                continue
            spec = factors.instance(unit.instance_type).value
            options: list[tuple[str, dict[str, str], pj.UnitState, float]] = []
            if arm := targets.graviton_equivalent(factors, spec):
                state = pj.UnitState(arm, unit.count, unit.region, unit.hours_per_year)
                params = {"target_instance_type": arm, "image_param": "ami_arm64"}
                options.append(("graviton", params, state, u_cpu))
            zone = REGION_TIME_ZONES.get(unit.region)  # without one, no hours can be suggested
            may_stop = all(c.policy.schedule_allowed(known) for known, _ in tags)
            if zone and not unit.schedules and may_stop:
                hours = pj.hours_per_year([(on_cron, "", 1), (off_cron, "", 0)])
                params = {
                    "on_cron": on_cron,
                    "off_cron": off_cron,
                    "time_zone": zone,
                    "min_on": str(unit.count),
                }
                state = pj.UnitState(unit.instance_type, unit.count, unit.region, hours)
                options.append(("schedule", params, state, u_cpu))
            max_p95 = float(c.policy.thresholds["rightsize_target_p95_max"])
            p95 = obs.p95_cpu if obs and obs.p95_cpu is not None else u_cpu
            for alt in targets.smaller_sizes(factors, spec):
                if p95 * spec.vcpu / alt.vcpu <= max_p95:
                    t = alt.instance_type
                    state = pj.UnitState(t, unit.count, unit.region, unit.hours_per_year)
                    u_new = min(1.0, u_cpu * spec.vcpu / alt.vcpu)
                    options.append(("rightsize", {"target_instance_type": t}, state, u_new))
                    break
            for template, params, state, u in options:
                target = resource
                if template != "schedule":  # the others edit the launch template, in its own file
                    target = resource.model_copy(
                        update={"tf_file": template_file, "tf_address": template_address}
                    )
                file = target.tf_file
                if template not in (allowed if template == "schedule" else edits) or not file:
                    continue
                text = files_here.get(file)  # with its own line endings
                if text is None:
                    continue
                fact = SavingFact(
                    ledger_event_id=0,  # until it is in the ledger
                    address=p.address,
                    project=project.name,
                    before=_of(head_state),
                    after=_of(state),
                    cpu_before=u_cpu,
                    cpu_after=u,
                    gpu=u_gpu,
                )
                saving = figures.saving(fact, p, factors, gate_cfg)
                if saving[0] < 0:
                    out.append(
                        Option(
                            project,
                            template,
                            params,
                            target,
                            inside + file,
                            text,
                            state,
                            view,
                            p.basis,
                            fact,
                            saving,
                        )
                    )
        if limited:
            c.note(project, _limited_note(limited))
        return out

    def _checked(
        self,
        c: _Ctx,
        cfg: tf.TofuConfig,
        outcomes: list[Outcome],
        code: Path,
        texts: dict[str, str | None],
    ) -> list[GateSuggestion]:
        """The suggestions that save most, each planned (invariant 7). The largest saving is tried
        first, so none is planned that would not be shown."""
        options = [o for x in outcomes if not x.reason for o in x.options]
        options.sort(key=lambda o: o.saving[0])
        out: list[GateSuggestion] = []
        keep = int(c.policy.gate["max_suggestions"])
        ws: tf.Workspace | None = None
        of: Project | None = None
        with ExitStack() as stack:
            for tried, o in enumerate(options):
                if len(out) >= keep:
                    break
                if tried == MAX_CHECKS:
                    c.notes.append(f"suggestions stopped after {MAX_CHECKS} were tried")
                    break
                try:
                    c.budget.check()
                    if ws is None or o.project != of:  # a new one for each turn of a project,
                        # because the shared data directory has the modules of the last one only
                        ws, of = self._workspace(cfg, code, o.project, own_data=False), o.project
                        stack.enter_context(ws)
                        ws.add_file(
                            safety.OVERRIDE_FILE, safety.offline_override(texts, o.project.dir)
                        )
                    if (one := self._check(c, ws, o, texts)) is not None:
                        out.append(one)
                        if o.file in c.moved:
                            c.note(
                                o.project,
                                f"others have changed {o.file} since the branch began; bring the "
                                "branch up to date before using a suggestion for it",
                            )
                except BudgetExceeded as exc:
                    c.notes.append(f"suggestions stopped at ceiling {exc.ceiling}")
                    break
                except (tf.TofuError, OSError, ValueError) as exc:
                    # The figures are known, and do not depend on a suggestion.
                    c.ledger.append(
                        state=STATE,
                        kind="fallback",
                        agent="validator",
                        payload={"error": str(exc)},
                        detail={
                            "address": o.fact.address,
                            "suggestion": o.template,
                            "reason": "OpenTofu could not run; dropped",
                            **({"project": o.project.name} if o.project.name else {}),
                        },
                    )
                    ws = None
        return out

    def _check(
        self, c: _Ctx, ws: tf.Workspace, o: Option, texts: dict[str, str | None]
    ) -> GateSuggestion | None:
        """The suggestion, if its plan passes and does what its figure is for."""
        named = {"project": o.project.name} if o.project.name else {}
        address, file = o.fact.address, str(o.target.tf_file)

        def drop(agent: str, reason: str, **more: Any) -> None:
            c.ledger.append(
                state=STATE,
                kind="fallback",
                agent=agent,
                detail={"address": address, "suggestion": o.template, "reason": reason, **named},
                **more,
            )

        try:
            files = patches.render(o.template, o.target, o.text, o.params)  # type: ignore[arg-type]
        except (patches.PatchError, KeyError, ValueError) as exc:
            drop("strategist", str(exc)[:200])
            return None
        start = len(ws.history)
        try:
            result, plan = ws.check_json(files)
        finally:
            _ledger_history(c, ws, start, "validator", suggestion=o.template, **named)
        if not result.ok:
            drop("validator", "plan failed; dropped", payload={"stderr_tail": result.stderr_tail})
            return None
        try:
            done = locate.with_regions(
                planjson.planned(plan or {}), texts | {o.file: files[file]}, o.project.dir
            )
            fits = _does_what_it_says(diff_collector.view(done), o.head, address, o.state)
        except (planjson.PlanError, RecursionError):
            fits = False
        if not fits:
            drop("validator", "its plan does not have the effect it is for; dropped")
            return None
        delta, low, high, f_low, f_high = o.saving
        event = c.ledger.append(
            state=STATE,
            kind="decision",
            agent="strategist",
            payload={
                "suggestion": o.template,
                "params": o.params,
                "delta": delta,
                "low": low,
                "high": high,
                "factors_low": f_low,
                "factors_high": f_high,
                "basis": o.basis,
            },
            detail={
                "address": address,
                "suggestion": o.template,
                "kg_co2e_yr_delta_vs_head": delta,
                "factor_version": c.factors.version,
                "methodology_version": METHODOLOGY_VERSION,
                "tier": "annual",
                **named,
            },
        )
        c.savings.append(o.fact.model_copy(update={"ledger_event_id": event.seq}))
        return GateSuggestion(
            address=address,
            project=o.project.name,
            template=o.template,  # type: ignore[arg-type]
            params=o.params,
            kg_co2e_yr_delta_vs_head=delta,
            plan_ok=True,
            diff=_diff(o.file, o.text, files[file]),
            basis=o.basis,  # type: ignore[arg-type]
            kg_co2e_yr_delta_low=low,
            kg_co2e_yr_delta_high=high,
            kg_co2e_yr_factors_low=f_low,
            kg_co2e_yr_factors_high=f_high,
            ledger_event_id=event.seq,
        )

    def _guardrails(
        self, c: _Ctx, resource: Resource, tags: Sequence[tuple[dict[str, str], frozenset[str]]]
    ) -> tuple[list[str], list[str], list[str]]:
        """(allowed interventions, what blocks, what suppresses). One edit changes every instance
        of a `count` or `for_each`, so it is allowed only where the tags of each allow it. `tags`
        come with those that are unclear."""
        found = [
            c.policy.evaluate(
                resource.model_copy(update={"tags": known}), self.clock().date(), unclear
            )
            for known, unclear in tags
        ]
        return (
            [i for i in found[0].allowed if all(i in v.allowed for v in found)],
            sorted({b for v in found for b in v.blocked_by}),
            sorted({b for v in found for b in v.suppressed_by}),
        )

    # ---- result ----------------------------------------------------------------------------

    def _keep_inputs(
        self, c: _Ctx, run_dir: Path, shown: set[int | None], reason: str | None
    ) -> None:
        """What the result is made from, for the evidence and a replay (ADR-0053)."""
        inputs = RunInputs(
            policy=c.policy.raw,
            suppressions=c.suppressions,
            policy_source=c.config_sources["policy"],
            suppressions_source=c.config_sources["suppressions"],
            factors_version=c.factors.version,
            factors_sha256=c.factors.sha256,
            methodology_version=METHODOLOGY_VERSION,
            data_origin=self.s.data_origin,
            prices=figures.prices_of(c.prices, c.facts),
            facts=c.facts,
            savings=[x for x in c.savings if x.ledger_event_id in shown],
            reason=reason,
        )
        evidence.write(run_dir / evidence.INPUTS, inputs)

    def _record(self, c: _Ctx, projections: list[Projection]) -> int:
        """One event holds every projection, so a published figure names it (invariant 4)."""
        event = c.ledger.append(
            state=STATE,
            kind="decision",
            agent="quantifier",
            payload=[p.model_dump(mode="json") for p in projections],
            detail={
                "projections": len(projections),
                "tier": "annual",
                "methodology": METHODOLOGY_VERSION,
                "cost_unknown": sum(p.quantified and p.usd_yr_delta is None for p in projections),
            },
        )
        return event.seq

    def _finisher(
        self,
        c: _Ctx,
        run_dir: Path,
        tracker: Tracker,
        t0: float,
        started: datetime,
        base_sha: str,
        head_sha: str,
    ) -> Callable[..., GateRun]:
        def finish(
            outcomes: list[Outcome],
            suggestions: Sequence[GateSuggestion] = (),
            reason: str | None = None,
            code: NotEvaluated | None = None,
            told: bool = False,
        ) -> GateRun:
            """`reason`: why the whole result is not evaluated, and `code` is what it then is.
            `told`: there is a note to show."""
            return self._finish(
                c,
                run_dir,
                tracker,
                t0,
                started,
                base_sha,
                head_sha,
                outcomes,
                list(suggestions),
                reason,
                code if reason else None,
                told,
            )

        return finish

    def _finish(
        self,
        c: _Ctx,
        run_dir: Path,
        tracker: Tracker,
        t0: float,
        started: datetime,
        base_sha: str,
        head_sha: str,
        outcomes: list[Outcome],
        suggestions: list[GateSuggestion],
        reason: str | None,
        code: NotEvaluated | None,
        told: bool,
    ) -> GateRun:
        gate_cfg = c.policy.gate
        changes, projections = [], []
        machines: list[PredictedMachine] = []
        for o in outcomes:
            name = {"project": o.project.name}
            changes += [x.model_copy(update=name) for x in o.changes]
            projections += [x.model_copy(update=name) for x in o.projections]
            machines += [x.model_copy(update=name) for x in o.machines]
        failed = [o for o in outcomes if o.reason]
        if failed and not reason:
            reason, codes = failed[0].reason, {o.code for o in failed}
            code = failed[0].code if len(codes) == 1 else "several"
            if failed[0].project.name:
                reason = f"{len(failed)} of {len(outcomes)} projects could not be evaluated"
        no_comment = not reason and not told and all(o.nothing for o in outcomes)
        event_id = self._record(c, projections) if any(o.projections for o in outcomes) else None
        self._keep_inputs(c, run_dir, {g.ledger_event_id for g in suggestions}, reason)
        source: PlanSource = self.plans.source if self.plans else "sandbox"
        evaluated = GateResult(
            pr_number=self.pr,
            base_sha=base_sha,
            head_sha=head_sha,
            status="not_evaluated",  # until the verdict below
            reason_code=code,
            net_kg_co2e_yr=0.0,
            net_kg_co2e_yr_low=0.0,
            net_kg_co2e_yr_high=0.0,
            changes=changes,
            projections=projections,
            suggestions=suggestions,
            projects=[
                ProjectResult(
                    name=o.project.name,
                    dir=o.project.dir,
                    workspace=o.project.workspace,
                    reason=o.reason,
                    reason_code=o.code,
                )
                for o in outcomes
                if o.project.name
            ],
            ledger_run_id=c.ledger.run_id,
            projection_event_id=event_id,
            data_origin=self.s.data_origin,
            plan_source=source,
            methodology_version=METHODOLOGY_VERSION,
            price_source=c.prices.source if c.prices else None,
            price_as_of=c.prices.as_of if c.prices else "",
            assumed_band=tuple(float(x) for x in gate_cfg["assumed_utilisation_band"]),
            assumed_gpu=float(gate_cfg["assumed_gpu_utilisation"]),
        )
        judged = judge(evaluated, gate_cfg, reason)
        evaluated, reason, status = judged.result, judged.reason, judged.result.status
        net = evaluated.net_kg_co2e_yr
        measurement = tracker.stop()
        runtime_s = time.monotonic() - t0
        energy_wh = measurement.energy_kwh * 1000 if measurement else None
        energy_label = measurement.label if measurement else None
        # The artefact a separate, privileged publish step reads (GATE §5, THREAT_MODEL B5).
        evaluation = GateEvaluation(
            repo=self.repo or "local",
            result=evaluated,
            reason=reason,
            notes=list(c.notes),
            comment=not no_comment,
            sources=c.sources,
            runtime_s=runtime_s,
            energy_wh=energy_wh,
            energy_label=energy_label,
        )
        (run_dir / "evaluation.json").write_text(
            evaluation.model_dump_json(indent=1), encoding="utf-8"
        )
        result = evaluated
        if status == "ack_required" and self.scm is not None and self.pr:
            need = approval.needs(projections, gate_cfg, judged.dirs)
            given = accept(c.ledger, self.scm, self.pr, gate_cfg, need, head_sha, net, STATE)
            result = accepted(judged, given.by, given.reason, given.how, given.not_enough)
            status = result.status
        comment = None
        if not no_comment:
            comment = reporter.gate_comment(
                result,
                gate_cfg,
                c.factors,
                int(c.policy.thresholds["lookback_days"]),
                runtime_s,
                energy_wh,
                energy_label,
                reason,
                c.notes,
            )
        prediction = GatePrediction(
            repo=self.repo or "local",
            pr_number=self.pr,
            head_sha=head_sha,
            base_sha=base_sha,
            created_at=started,
            factor_version=c.factors.version,
            methodology_version=METHODOLOGY_VERSION,
            projections=projections,
            machines=machines,
        )
        (run_dir / "prediction.json").write_text(
            prediction.model_dump_json(indent=1), encoding="utf-8"
        )
        (run_dir / "gate_result.json").write_text(
            result.model_dump_json(indent=1), encoding="utf-8"
        )
        if comment:
            (run_dir / "comment.md").write_text(comment, encoding="utf-8", newline="\n")
        url, unwritten = None, False
        if comment and self.scm is not None and self.pr:
            url = upsert(c.ledger, self.scm, self.pr, comment, status.upper())
            unwritten = url is None  # nothing else tells the pull request (ADR-0060)
        if self.scm is not None:
            record_usage(c.ledger, self.scm, status.upper())
        c.ledger.append(
            state=status.upper(),
            kind="transition",
            detail={
                "status": status,
                "net_kg_co2e_yr": net,
                "low": result.net_kg_co2e_yr_low,
                "high": result.net_kg_co2e_yr_high,
            },
        )
        code = "comment_not_written" if unwritten else result.reason_code
        self._seal(c.ledger, status, c.factors, head_sha, code)
        failing = conclusion(status, gate_cfg) == "failure"
        exit_code = 2 if unwritten else 1 if failing and self.scm is not None else 0
        return GateRun(result, comment, run_dir, exit_code, url, c.notes, failing)


def _diff(path: str, old: str, new: str) -> str:
    from emissiongate.agents.validator import unified_diff

    return unified_diff(path, old, new)
