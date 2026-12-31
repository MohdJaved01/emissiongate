"""Run-level and candidate-level state machines (ARCHITECTURE §3–4). Plain Python, no framework.

SCOPED -> COLLECTING -> QUANTIFIED -> RANKED -> DELIVERING -> DONE, with BUDGET_STOPPED and FAILED.
`checkpoint.json` is written before every transition; every transition is a ledger event.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import tempfile
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path

from emissiongate.agents import collector, decider, quantifier, strategist, validator
from emissiongate.agents.context import RunContext
from emissiongate.config import Settings
from emissiongate.contracts import Candidate, CodeRef, PullRequestDraft, RunManifest
from emissiongate.core import grid, planjson, safety
from emissiongate.core.consumer import ConfigError
from emissiongate.core.delivery import policy_key
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.interventions import Valuation
from emissiongate.core.ledger import Ledger, LedgerWriteError
from emissiongate.core.methodology import METHODOLOGY_VERSION
from emissiongate.core.policy import Policy
from emissiongate.core.projects import Project
from emissiongate.core.sci import sci
from emissiongate.orchestrator import checkpoint, code, evidence, pricing, resume
from emissiongate.orchestrator.budget import Budget, BudgetExceeded
from emissiongate.orchestrator.configuration import trusted_settings
from emissiongate.orchestrator.evidence import About
from emissiongate.orchestrator.measure import Measurement, Tracker
from emissiongate.report import sanitize
from emissiongate.report.render import change_summary, published_delta, render
from emissiongate.tools import gitrefs, tf

log = logging.getLogger(__name__)
MINUS = "−"

Progress = Callable[[str, dict], None]


@dataclass
class SweepResult:
    manifest: RunManifest
    run_dir: Path
    drafts: list[PullRequestDraft] = field(default_factory=list)
    strategy: strategist.Strategy | None = None
    records: dict = field(default_factory=dict)


def new_run_id(mode: str, seed: int, now: datetime) -> str:
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}-{mode}-s{seed}"


def latest_snapshot(snapshot_dir: Path) -> grid.GridSnapshot | None:
    files = sorted(snapshot_dir.glob("uk_london_*.json"))
    if not files:
        return None
    return grid.parse_snapshot(json.loads(files[-1].read_text(encoding="utf-8")))


def _title(template: str, rid: str, params: dict[str, str], delta: float, old: str | None) -> str:
    d = f"{delta:+,.1f}".replace("-", MINUS)
    titles = {
        "schedule": f"Schedule {rid} to its weekly activity window ({d} kgCO2e/yr)",
        "graviton": f"Move {rid} to Graviton {params.get('target_instance_type')} ({d} kgCO2e/yr)",
        "rightsize": (
            f"Rightsize {rid}: {old} to {params.get('target_instance_type')} ({d} kgCO2e/yr)"
        ),
        "storage_tier": f"Tier {rid} to {params.get('storage_class')} ({d} kgCO2e/yr)",
        "time_shift": f"Shift {rid} to a lower-carbon window ({d} kgCO2e/yr)",
    }
    return titles[template]


def _reconciliation(data_dir: Path, records: dict, facts: dict) -> list[dict]:
    path = data_dir / "ccft" / "monthly.csv"
    if not path.exists():
        return []
    monthly: dict[str, list[float]] = {}
    with path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            monthly.setdefault(row["region"], []).append(float(row["kg_co2e"]))
    bottom: dict[str, float] = {}
    for rid, rec in records.items():
        region = facts[rid].resource.region
        bottom[region] = bottom.get(region, 0.0) + rec.kg_co2e_yr / 12
    rows = []
    for region in sorted(bottom):
        if region not in monthly or not bottom[region]:
            continue
        ccft = sum(monthly[region]) / len(monthly[region])
        rows.append(
            {
                "region": region,
                "bottom_up": bottom[region],
                "ccft": ccft,
                "variance": (ccft - bottom[region]) / bottom[region] * 100,
            }
        )
    return rows


def _escalation_body(title: str, v: validator.Validation, origin: str, event: int) -> str:
    last = v.attempts[-1] if v.attempts else None
    command = last.command if last else "n/a"
    whose = "synthetic" if origin == "synthetic" else "customer"
    return (
        f"## ESCALATED: {sanitize.text(title)}\n\n"
        f"Data origin: {whose}. The figure is an estimate, from event #{event} of the run's "
        "ledger.\n\n"
        f"EmissionGate could not produce a change that passes `tofu plan` "
        f"({sanitize.text(v.error or 'no reason')}). "
        "A human should look at this candidate. No PR is proposed.\n\n"
        f"Last command: {sanitize.code(command)}\n\n"
        f"{sanitize.fence(last.stderr_tail if last else '')}\n"
    )


class Machine:
    def __init__(
        self,
        settings: Settings,
        mode: str,
        seed: int,
        approved_by: str,
        inject: tuple[str, ...] = (),
        llm: object | None = None,
        llm_note: str | None = None,
        progress: Progress | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        plan: Path | None = None,
        earlier: resume.Earlier | None = None,
    ) -> None:
        """`plan`: of the default branch, made against real state (ADR-0067). Without one the code
        is planned here, offline: that is the demo. `earlier`: a run that was stopped, whose
        finished fixes are taken (ADR-0070)."""
        self.settings = settings
        self.mode = mode
        self.seed = seed
        self.approved_by = approved_by
        self.inject = inject
        self.llm = llm
        self.llm_note = llm_note
        self.progress = progress or (lambda kind, data: None)
        self.clock = clock
        self.plan = plan
        self.earlier = earlier
        self._opened: tf.Workspace | None = None
        self._tree: code.Tree | None = None  # of a customer's code
        self._project = Project()
        self._code: CodeRef | None = None
        self._taken = 0  # fixes of an earlier run
        self.origin = settings.data_origin or "synthetic"
        if plan is not None and settings.data_origin is None:
            raise ValueError("with a plan, say whose data it is: EG_DATA_ORIGIN")

    def _transition(self, ctx: RunContext, to: str, data: dict | None = None) -> None:
        checkpoint.write(ctx.run_dir, to, {"run_id": ctx.run_id, **(data or {})})
        ctx.ledger.append(state=to, kind="transition", detail={"from": ctx.state, "to": to})
        self.progress("transition", {"from": ctx.state, "to": to})
        ctx.state = to

    def run(self) -> SweepResult:
        with ExitStack() as opened:  # the ledger, which `seal` closes, but not after a crash
            return self._run(opened)

    def _run(self, opened: ExitStack) -> SweepResult:
        s = self.settings
        started = self.clock()
        run_id = new_run_id(self.mode, self.seed, started)
        run_dir = s.runs_dir / run_id
        (run_dir / "prs").mkdir(parents=True, exist_ok=True)
        tracker = Tracker(s.country_iso)
        tracker.start()
        wall0 = time.monotonic()
        ledger = Ledger(run_dir / "ledger.sqlite", run_id, self.clock)
        opened.callback(ledger.close)
        policy = Policy.from_docs(s.policy(), s.suppressions())  # a repository's own comes later
        tofu_cfg = tf.TofuConfig(
            bin=s.tofu_bin, plugin_dir=s.tofu_plugin_dir, data_dir=s.cwd / ".eg-cache" / "tofu-data"
        )
        ctx = RunContext(
            run_id=run_id,
            run_dir=run_dir,
            mode=self.mode,
            data_dir=s.data_dir,
            estate_dir=s.estate_dir,
            factors=Factors.load(s.factors_dir / FACTORS_FILE),
            policy=policy,
            ledger=ledger,
            tofu=tofu_cfg,
            today=date.fromisoformat(started.date().isoformat()),
            now=started,
            origin=self.origin,
            llm=self.llm,
            budget=Budget(policy.ceilings),
            inject=self.inject,
        )
        ledger.append(
            state="SCOPED",
            kind="human_gate",
            detail={
                "gate": "Gate 1: scope and budget",
                "approved_by": self.approved_by,
                "mode": self.mode,
                "seed": self.seed,
                "data_origin": self.origin,
                "inventory": "plan-json" if self.plan else "sandbox",
                "inject": ",".join(self.inject),
                "resumes": self.earlier.run_id if self.earlier else None,
            },
        )
        self.progress("scoped", {"run_id": run_id, "approved_by": self.approved_by})
        final_state = "DONE"
        drafts: list[PullRequestDraft] = []
        validations: list[validator.Validation] = []
        draft_rows: list[dict] = []
        records: dict = {}
        strategy = strategist.Strategy()
        facts: list = []
        skipped: list = []
        stack = ExitStack()  # what is open until the run ends
        try:
            self._transition(ctx, "COLLECTING")
            if self.plan is not None:
                self._read_code(ctx, stack)
            ctx.prices, problem = pricing.load(
                s.data_dir, ledger, ctx.state, "collector", self.origin
            )
            ctx.notes += [problem] if problem else []
            ctx.grid_snapshot = latest_snapshot(s.grid_snapshot_dir)
            facts, skipped = collector.collect(ctx, *self._inventory(ctx, stack))
            self.progress("collected", {"facts": facts, "skipped": skipped})
            ctx.budget.check()

            self._transition(ctx, "QUANTIFIED")
            records, not_quantified = quantifier.quantify(ctx, facts)
            skipped += not_quantified
            self.progress("quantified", {"records": records, "facts": facts})

            self._transition(ctx, "RANKED")
            strategy = strategist.strategise(ctx, facts, records)
            self.progress("ranked", {"strategy": strategy})

            self._transition(
                ctx, "DELIVERING", {"candidates": [c.candidate_id for c in strategy.candidates]}
            )
            tools = self._tools(ctx)
            for cand in strategy.candidates:
                ctx.budget.check()
                if not ctx.budget.pr_slot():
                    self.progress("budget", {"reason": "max_prs_per_run"})
                    break
                resource = strategy.facts[cand.resource_id].resource
                key = resume.key(ctx, cand, resource, self._code, self._models(), tools)
                got = resume.taken(ctx, self.earlier, key, cand) if self.earlier else None
                if got is None:
                    if (ws := self._workspace(ctx, stack)) is None:
                        break
                    v, decided_by = self._validated(ctx, ws, strategy, cand)
                    said = None
                else:
                    v, decided_by, said = got
                    self._taken += 1
                validations.append(v)
                valuation = strategist.revalue(ctx, strategy, v.decision)
                if v.ok:
                    said = said or resume.Said(*decider.narrate(ctx, cand, valuation))
                    resume.record(ctx, key, cand, v, decided_by, said)
                draft, row = self._draft(
                    ctx, strategy, cand, v, valuation, records, decided_by, said
                )
                drafts.append(draft)
                draft_rows.append(row)
                if draft.status == "drafted":
                    ctx.budget.charge_pr()
                self.progress("validated", {"candidate": cand, "validation": v, "row": row})
            if self.earlier:
                n = len(self.earlier.finished)
                ctx.notes.append(
                    f"{self._taken} of {n} finished fixes are from {self.earlier.run_id}"
                )
            self._transition(ctx, "DONE")
        except BudgetExceeded as exc:
            final_state = "BUDGET_STOPPED"
            ledger.append(state="BUDGET_STOPPED", kind="budget", detail={"ceiling": exc.ceiling})
            checkpoint.write(run_dir, "BUDGET_STOPPED", {"run_id": run_id})
            self.progress("budget", {"reason": exc.ceiling})
        except (FileNotFoundError, planjson.PlanError, tf.TofuError, ConfigError) as exc:
            final_state = "FAILED"
            ledger.append(
                state="FAILED",
                kind="tool_call" if isinstance(exc, tf.TofuError) else "error",
                agent="validator" if isinstance(exc, tf.TofuError) else "orchestrator",
                tool="tofu.init" if isinstance(exc, tf.TofuError) else None,
                detail={"error": str(exc)[:500]},
            )
            checkpoint.write(run_dir, "FAILED", {"run_id": run_id, "error": str(exc)})
            self.progress("failed", {"error": str(exc)})
        except LedgerWriteError:
            checkpoint.write(run_dir, "FAILED", {"run_id": run_id, "error": "ledger write failed"})
            raise
        finally:
            stack.close()

        measurement = tracker.stop()
        wall = time.monotonic() - wall0
        proposed_kg = sum(r["kg_saved"] for r in draft_rows)
        manifest = self._manifest(
            ctx,
            started,
            final_state,
            facts,
            skipped,
            records,
            drafts,
            validations,
            measurement,
            wall,
            proposed_kg,
        )
        (run_dir / "manifest.json").write_text(manifest.model_dump_json(indent=1), encoding="utf-8")
        index = [
            d.model_dump(mode="json")
            | {
                "resource_id": d.candidate_id.split(":")[0],
                "intervention": d.candidate_id.split(":")[1],
            }
            for d in drafts
        ]
        (run_dir / "prs" / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
        (run_dir / "strategy.json").write_text(
            json.dumps(
                {
                    "carbon_order": [
                        c.resource_id
                        for c in sorted(strategy.candidates, key=lambda c: c.rank_carbon)
                    ],
                    "cost_order": [
                        rid
                        for _, rid in sorted(
                            (c.rank_cost, c.resource_id) for c in strategy.candidates if c.rank_cost
                        )
                    ],
                    "advisories": [a.model_dump() for a in strategy.advisories],
                    "no_action": strategy.no_action,
                },
                indent=1,
            ),
            encoding="utf-8",
        )
        self._report(ctx, manifest, facts, skipped, records, strategy, draft_rows)
        evidence.seal(ledger, "sweep", s, self.clock(), About(final_state), ctx.factors)
        return SweepResult(manifest, run_dir, drafts, strategy, records)

    # ---- the inventory (ADR-0067) -----------------------------------------------------------

    def _inventory(
        self, ctx: RunContext, stack: ExitStack
    ) -> tuple[planjson.Side, planjson.Side | None]:
        """What runs, and what will run once pending changes are applied; None if that is the
        same."""
        if self.plan is None:
            ws = self._workspace(ctx, stack)
            assert ws is not None  # without a plan it raises
            _, doc = ws.baseline()
            assert doc is not None
            return planjson.planned(doc), None
        with self.plan.open("rb") as f:
            raw = f.read(planjson.MAX_BYTES + 1)
        doc = planjson.load(raw)
        ctx.ledger.append(  # nothing from inside it: it holds secrets
            state=ctx.state,
            kind="tool_call",
            agent="collector",
            tool="plan.read",
            detail={
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "format_version": doc["format_version"],
                "written_by_version": doc["terraform_version"],
            },
        )
        found = planjson.changes(doc)
        return found.before, found.after

    def _read_code(self, ctx: RunContext, stack: ExitStack) -> None:
        """A customer's code and configuration, from the commit that is checked out. What is only
        on the disk is not in it, for example a file of variables with secrets."""
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="eg-code-")))
        where = self.settings.estate_dir
        try:
            tree = code.of_commit(where, "HEAD", tmp / "tree", ctx.ledger, ctx.state)
        except gitrefs.GitError as exc:
            raise ConfigError(f"{where} is not in a git repository with a commit: {exc}") from None
        s, ctx.policy, _ = trusted_settings(
            self.settings, gitrefs.toplevel(where), tree.commit, tmp, ctx.ledger, ctx.state
        )
        ctx.budget = Budget(ctx.policy.ceilings)
        self._ask_no_model_that_the_repository_forbids(ctx)
        self._project = next(
            (p for p in s.projects if p.dir == tree.directory), Project(tree.directory)
        )
        self._tree, ctx.estate_dir = tree, tree.folder
        ctx.project, ctx.alone = self._project.name or tree.directory, len(s.projects) < 2
        self._code = CodeRef(commit=tree.commit, directory=tree.directory)

    def _ask_no_model_that_the_repository_forbids(self, ctx: RunContext) -> None:
        """The policy of whoever runs this allowed it. The repository's own has a say too."""
        if self.llm is None:
            return
        from emissiongate.llm.factory import refusal

        if why := refusal(self.settings, ctx.policy):
            self.llm = ctx.llm = None
            self.llm_note = (
                f"{why}, by the repository's policy; rule-based choices, templated prose."
            )
            ctx.notes.append(self.llm_note)

    def _open(self, ctx: RunContext, stack: ExitStack) -> tf.Workspace:
        """The code, ready to be planned: the demo's as it is, a customer's only if the gate would
        plan it, and with the gate's provider settings (ADR-0023, ADR-0024)."""
        if self._tree is None:
            return stack.enter_context(tf.Workspace(ctx.tofu, ctx.estate_dir))
        project = self._project
        if wrong := code.unsafe(self._tree, project):
            raise tf.TofuError("it is not planned for safety: " + "; ".join(wrong[:3]))
        cfg = replace(ctx.tofu, sandbox=True)
        ws = stack.enter_context(
            tf.Workspace(cfg, self._tree.top, project.dir, project.workspace, project.var_files)
        )
        # Not the one in the current directory: its list of modules may come with somebody's code,
        # and name a directory that the check above has not seen (THREAT_MODEL B9.14).
        ws.cfg = replace(cfg, data_dir=ws.home / "tofu-data")
        try:
            override = safety.offline_override(self._tree.files, project.dir)
        except ValueError as exc:
            raise tf.TofuError(str(exc)) from None
        ws.add_file(safety.OVERRIDE_FILE, override)
        return ws

    def _workspace(self, ctx: RunContext, stack: ExitStack) -> tf.Workspace | None:
        """Where fixes are planned. Code that needs more than the mirror's providers cannot be
        planned here. With a plan the figures do not depend on that, so the run goes on."""
        if self._opened is not None:
            return self._opened
        ws = None
        try:
            try:
                ws = self._open(ctx, stack)
                result, doc = ws.baseline()  # planned once for all
            finally:
                for cmd in ws.history if ws is not None else ():
                    ctx.ledger.append(
                        state=ctx.state,
                        kind="tool_call",
                        agent="collector",
                        tool=f"tofu.{cmd.args[0]}",
                        duration_ms=cmd.duration_ms,
                        detail={"exit_code": cmd.exit_code},
                    )
            if doc is None:
                raise tf.TofuError(f"the code cannot be planned: {result.stderr_tail}")
        except tf.TofuError as exc:
            if self.plan is None:
                raise
            ctx.ledger.append(
                state=ctx.state,
                kind="fallback",
                agent="validator",
                detail={"error": str(exc)[:500]},
            )
            ctx.notes.append("The code cannot be planned here, so no fix was made")
            return None
        self._opened = ws
        return ws

    # ---- helpers ---------------------------------------------------------------------------

    def _validated(
        self, ctx: RunContext, ws: tf.Workspace, strategy: strategist.Strategy, cand: Candidate
    ) -> tuple[validator.Validation, str]:
        decision, decided_by = decider.decide(ctx, strategy, cand)
        self.progress("decided", {"candidate": cand, "decision": decision, "by": decided_by})
        v = validator.validate(
            ctx,
            ws,
            strategy.facts[cand.resource_id],
            cand,
            decision,
            strategy.verdicts[cand.resource_id].forbid,
            decider.repair_fn(ctx),
            int(ctx.policy.ceilings["max_repair_attempts"]),
        )
        return v, decided_by

    def _draft(
        self,
        ctx: RunContext,
        strategy: strategist.Strategy,
        cand: Candidate,
        v: validator.Validation,
        valuation: Valuation,
        records: dict,
        decided_by: str,
        said: resume.Said | None,
    ) -> tuple[PullRequestDraft, dict]:
        rid = cand.resource_id
        f = strategy.facts[rid]
        old_type = f.resource.instance_type
        delta = published_delta(valuation.kg_co2e_before_yr, valuation.kg_co2e_after_yr)
        title = _title(cand.intervention, rid, v.decision.params, delta, old_type)
        valued_event = strategist.ledger_valuation(ctx, valuation, "validator")
        if v.ok:
            assert said is not None
            body = render(
                "pr_body.md.j2",
                title=title,
                mode=ctx.mode,
                origin=ctx.origin,
                cost=strategist.cost(ctx, valuation.usd_saved_yr),
                run_id=ctx.run_id,
                v=valuation,
                change=change_summary(cand.intervention, v.decision.params, old_type),
                narrative=said.narrative,
                narrative_source=said.source,
                risks=said.risks,
                util=f.util,
                resource=f.resource,
                attempts=len(v.attempts),
                record=records[rid],
                event_ids=v.event_ids,
                valued_event=valued_event,
                diff=v.diff,
            )
        else:
            body = _escalation_body(title, v, ctx.origin, valued_event)
        directory = self._code.directory if self._code else ""
        figure = (valuation.kg_co2e_saved_yr, valued_event)
        draft = validator.draft(
            cand, v, title, body, ctx.origin, directory, figure, f.meta.get("since")
        )
        name = f"{rid}.md" if v.ok else f"{rid}.escalated.md"
        (ctx.run_dir / "prs" / name).write_text(body, encoding="utf-8", newline="\n")
        row = {
            "file": name,
            "resource_id": rid,
            "title": title,
            "template": cand.intervention,
            "delta": delta,
            "attempts": len(v.attempts),
            "repaired": len(v.attempts) > 1 and v.ok,
            "decided_by": decided_by,
            "narrative_source": said.source if said else "template",
            "status": draft.status,
            "kg_saved": valuation.kg_co2e_saved_yr if v.ok else 0.0,
        }
        return draft, row

    def _manifest(
        self,
        ctx: RunContext,
        started: datetime,
        final_state: str,
        facts: list,
        skipped: list,
        records: dict,
        drafts: list[PullRequestDraft],
        validations: list,
        measurement: Measurement | None,
        wall_s: float,
        proposed_kg: float,
    ) -> RunManifest:
        summary = ctx.ledger.summary()
        in_scope = len({f.resource.resource_id for f in facts} | {r for r, _ in skipped})
        drafted = sum(1 for d in drafts if d.status == "drafted")
        sci_result = None
        if measurement is not None:
            sci_result = sci(
                energy_kwh=measurement.energy_kwh,
                energy_label="measured" if measurement.label == "measured" else "estimated",
                tracking_method=measurement.tracking_method,
                grid_g_per_kwh=measurement.g_per_kwh,
                grid_source=measurement.grid_source,
                run_seconds=wall_s,
                device_embodied_kg=self.settings.device_embodied_kg_co2e,
                device_lifespan_years=self.settings.device_lifespan_years,
                proposed_kg_yr=proposed_kg,
                merged_kg_yr=None,
                accepted_recommendations=0,
                missing=[
                    *(["inference"] if getattr(self.llm, "elsewhere", False) else []),
                    *(["earlier_run"] if self._taken else []),
                ],  # type: ignore[arg-type]
            )
        return RunManifest(
            run_id=ctx.run_id,
            mode=self.mode,  # type: ignore[arg-type]
            data_origin=self.origin,
            price_source=ctx.prices.source if ctx.prices else None,
            price_as_of=ctx.prices.as_of if ctx.prices else "",
            code=self._code,
            policy_sha256=policy_key(ctx.policy.raw),
            notes=ctx.notes,
            seed=self.seed,
            started_at=started,
            finished_at=self.clock(),
            final_state=final_state,  # type: ignore[arg-type]
            approved_by=self.approved_by,
            coverage=len(records) / in_scope if in_scope else 0.0,
            counts={
                "in_scope": in_scope,
                "quantified": len(records),
                "candidates": len(drafts),
                "drafted": drafted,
                "opened": 0,
                "escalated": sum(1 for d in drafts if d.status == "escalated"),
                "skipped": len(skipped),
            },
            llm={
                "calls": summary["llm_calls"],
                "prompt_tokens": summary["prompt_tokens"],
                "completion_tokens": summary["completion_tokens"],
                "fallbacks": summary["fallbacks"],
            },
            repair_attempts=sum(max(0, len(v.attempts) - 1) for v in validations),
            first_attempt_plan_success=(
                sum(1 for v in validations if v.first_attempt_ok) / len(validations)
                if validations
                else None
            ),
            factors_version=ctx.factors.version,
            methodology_version=METHODOLOGY_VERSION,
            models=self._models(),
            tofu_version=self._tofu_version(ctx),
            sci=sci_result,
        )

    def _models(self) -> dict[str, str]:
        if self.llm is None:
            return {}
        s = self.settings
        named = {
            "small": f"{s.model_small}@{s.think_small}",
            "large": f"{s.model_large}@{s.think_large}",
        }
        return named | ({"provider": s.llm_provider} if s.llm_provider != "ollama" else {})

    def _tools(self, ctx: RunContext) -> str:
        """What plans here, for the key of a finished fix."""
        tools = tf.identity(ctx.tofu)
        sha256 = hashlib.sha256(tools.encode()).hexdigest()
        ctx.ledger.append(
            state=ctx.state,
            kind="tool_call",
            agent="orchestrator",
            tool="tofu.identity",
            detail={"version": tools.partition("\n")[0] or None, "sha256": sha256},
        )
        return tools

    def _tofu_version(self, ctx: RunContext) -> str | None:
        version = tf.version(ctx.tofu)
        ctx.ledger.append(
            state=ctx.state,
            kind="tool_call",
            agent="orchestrator",
            tool="tofu.version",
            detail={"version": version},
        )
        return version

    def _report(
        self,
        ctx: RunContext,
        manifest: RunManifest,
        facts: list,
        skipped: list,
        records: dict,
        strategy: strategist.Strategy,
        draft_rows: list[dict],
    ) -> Path:
        facts_by_id = {f.resource.resource_id: f for f in facts}
        rows = sorted(records.items(), key=lambda kv: -kv[1].kg_co2e_yr)
        delivered = {r["resource_id"]: r for r in draft_rows if r["status"] == "drafted"}
        selected = {c.candidate_id for c in strategy.candidates}
        below = {
            (a.resource_id, a.reason.split(":")[0])
            for a in strategy.advisories
            if a.kind == "below_threshold"
        }
        by_hand = {a.resource_id for a in strategy.advisories if a.kind == "by_hand"}
        ranking = []
        for cid, (rc, rcost) in sorted(strategy.ranks_all.items(), key=lambda kv: kv[1][0]):
            rid, _, intervention = cid.rpartition(":")
            if rid in delivered and delivered[rid]["template"] == intervention:
                outcome = "PR drafted"
            elif (rid, intervention) in below:
                outcome = "advisory: below carbon threshold"
            elif rid in by_hand:
                outcome = "advisory: its code is not edited"
            elif cid in selected:
                outcome = "selected, not delivered"
            else:
                outcome = "alternative (smaller carbon saving)"
            v = strategy.valuations[cid]
            ranking.append(
                {
                    "tiers": ", ".join(sorted({p.tier for p in v.provenance} - {"vendored"})),
                    "event": strategy.valuation_events.get(cid),
                    "cid": cid,
                    "rank_carbon": rc,
                    "rank_cost": rcost,
                    "v": strategy.valuations[cid],
                    "outcome": outcome,
                }
            )
        refused = len({a.resource_id for a in strategy.advisories} | set(strategy.no_action))
        html = render(
            "report.html.j2",
            m=manifest,
            records=[(facts_by_id[rid].resource, rec) for rid, rec in rows],
            totals={
                "estate_kg": sum(r.kg_co2e_yr for r in records.values()),
                "proposed_kg": sum(r["kg_saved"] for r in draft_rows),
            },
            drafted=sum(1 for r in draft_rows if r["status"] == "drafted"),
            refused=refused,
            ranking=ranking,
            advisories=strategy.advisories,
            no_action=strategy.no_action,
            drafts=draft_rows,
            ledger=ctx.ledger.summary(),
            reconciliation=_reconciliation(ctx.data_dir, records, facts_by_id),
            llm_note=self.llm_note,
            skipped=skipped,
            grid_attribution=ctx.grid_snapshot is not None,
        )
        path = ctx.run_dir / "report.html"
        path.write_text(html, encoding="utf-8", newline="\n")
        return path


__all__ = ["Machine", "SweepResult", "latest_snapshot", "new_run_id"]
