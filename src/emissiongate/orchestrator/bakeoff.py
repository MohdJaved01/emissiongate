"""`emissiongate bakeoff`: the same questions to each model, by the prompts of a real run
(ADR-0013, ADR-0071). A person runs it: it needs a model."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from types import SimpleNamespace

from pydantic import ValidationError

from emissiongate.config import Settings
from emissiongate.contracts import BakeoffRow, Candidate, LlmCase, PatchDecision, PlanResult
from emissiongate.core import bakeoff as rule
from emissiongate.core import patches
from emissiongate.core.claims import any_numeric_claim
from emissiongate.core.ledger import Ledger
from emissiongate.core.policy import Policy
from emissiongate.llm import calls, factory
from emissiongate.llm.client import LLMTransport, Tier
from emissiongate.orchestrator.budget import Budget, BudgetExceeded
from emissiongate.orchestrator.measure import Tracker

log = logging.getLogger(__name__)
LEVELS = ("off", "low", "medium", "high")
CASES_MAX = 200


class BakeoffError(RuntimeError):
    """There is no result, or none that could be compared."""


def read_cases(folder: Path) -> list[tuple[str, LlmCase]]:
    found = []
    for path in sorted(folder.glob("*.json")):
        try:
            found.append((path.stem, LlmCase.model_validate_json(path.read_bytes())))
        except (OSError, ValidationError) as exc:
            raise BakeoffError(f"{path.name} is not a case: {str(exc)[:300]}") from exc
    if not 0 < len(found) <= CASES_MAX:
        raise BakeoffError(f"{folder} needs 1 to {CASES_MAX} cases")
    return found


def tiers(name: str, settings: Settings) -> tuple[Tier, Tier]:
    """`model`, or `model@level` for a level of its own."""
    model, at, level = name.rpartition("@")
    if not at:
        return Tier(name, settings.think_small), Tier(name, settings.think_large)
    if not model or level not in LEVELS:
        raise BakeoffError(f"{name}: write the model, then @ and {', '.join(LEVELS)}")
    return Tier(model, level), Tier(model, level)


def _candidate(case: LlmCase) -> Candidate:
    """No figure is in a prompt, so there is none here."""
    rid = case.resource.resource_id
    return Candidate(
        candidate_id=f"{rid}:{case.intervention}",
        resource_id=rid,
        intervention=case.intervention,
        options=case.options,
        default_params={o.name: o.allowed[0] for o in case.options},
        kg_co2e_saved_yr=0.0,
        kwh_saved_yr=0.0,
        usd_saved_yr=None,
        rank_carbon=1,
        rank_cost=None,
        confidence="low",
    )


def ask(ctx: SimpleNamespace, case: LlmCase) -> bool:
    """Whether the model's answer is one of the right ones."""
    cand = _candidate(case)
    if case.call == "narrative":
        value = SimpleNamespace(notes=(), params=cand.default_params)
        said = calls.narrative(ctx, cand, value)  # type: ignore[arg-type]
        return said is not None and not any_numeric_claim([said.summary, *said.risks])
    if case.call == "decide_patch":
        facts = {cand.resource_id: SimpleNamespace(resource=case.resource, util=case.load)}
        got = calls.decide_patch(ctx, SimpleNamespace(facts=facts, alternatives={}), cand)
    else:
        tried = PatchDecision(
            candidate_id=cand.candidate_id,
            template=case.intervention,
            params=case.tried,
            rationale="",
        )
        failed = PlanResult(
            ok=False, command="tofu plan", exit_code=1, stderr_tail=case.plan_error, attempt=1
        )
        got = calls.repair_params(ctx, cand, tried, failed)
    if got is None or patches.validate_params(cand, got):
        return False
    return all(got.params[k] in right for k, right in case.accepted.items())


def compare(
    transport: LLMTransport,
    small: Tier,
    large: Tier,
    cases: list[tuple[str, LlmCase]],
    ledger: Ledger,
    tracker: Tracker | None,
    budget: Budget,
) -> BakeoffRow:
    """One model. `tracker` None: its energy cannot be measured here."""
    llm = factory.LLM(transport, small, large)
    ctx = SimpleNamespace(llm=llm, ledger=ledger, budget=budget, state="WARMING")
    ask(ctx, cases[0][1])  # it is loaded into memory, which is not part of the comparison
    before = len(ledger.events())
    ctx.state = "COMPARING"
    if tracker:
        tracker.start()
    right = []
    try:
        for name, case in cases:
            budget.check()
            right.append(ask(ctx, case))
            ledger.append(
                state=ctx.state,
                kind="decision",
                agent="orchestrator",
                tool="bakeoff.case",
                model=small.model,
                detail={"case": name, "right": right[-1]},
            )
    except BudgetExceeded as exc:
        ledger.append(state=ctx.state, kind="budget", detail={"ceiling": exc.ceiling})
        raise BakeoffError(f"{small.model}: {exc}") from exc
    finally:
        spent = tracker.stop() if tracker else None
    asked = [e for e in ledger.events()[before:] if e.kind == "llm_call"]
    outcomes = [str(e.detail["outcome"]) for e in asked]
    if "error" in outcomes:
        why = next(e.detail["error"] for e in asked if e.detail["outcome"] == "error")
        raise BakeoffError(f"{small.model} could not be asked: {why}")
    return BakeoffRow(
        model=small.model,
        think=small.think if small.think == large.think else f"{small.think}/{large.think}",
        cases=len(cases),
        schema_valid_first_try=outcomes.count("valid") / len(cases),
        schema_valid_after_reask=(outcomes.count("valid") + outcomes.count("reasked")) / len(cases),
        decision_agreement=sum(right) / len(cases),
        prompt_tokens=sum(e.prompt_tokens or 0 for e in asked),
        completion_tokens=sum(e.completion_tokens or 0 for e in asked),
        median_latency_ms=int(median(e.duration_ms or 0 for e in asked)),
        energy_kwh=spent.energy_kwh if spent else None,
        energy_label=("measured" if spent.label == "measured" else "estimated") if spent else None,
    )


def table(rows: list[BakeoffRow], why: str) -> str:
    lines = [
        "| Model | Think | Cases | Valid at once | Valid after a second try | Right | "
        "Tokens in / out | Median ms | kWh per case |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        spent = (
            "not known"
            if r.energy_kwh is None
            else f"{r.energy_kwh / r.cases:.7f}, {r.energy_label}"
        )
        lines.append(
            f"| {r.model} | {r.think} | {r.cases} | {r.schema_valid_first_try:.0%} | "
            f"{r.schema_valid_after_reask:.0%} | {r.decision_agreement:.0%} | "
            f"{r.prompt_tokens} / {r.completion_tokens} | {r.median_latency_ms} | {spent} |"
        )
    return "\n".join([*lines, "", why, ""])


def run(
    settings: Settings,
    policy: Policy,
    models: list[str],
    cases_dir: Path,
    out: Path,
    print_: Callable[[str], None],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Path:
    """Ask every model everything. Returns the table; the rows and the ledger are beside it."""
    if why := factory.refusal(settings, policy):
        raise BakeoffError(why)
    chosen = [tiers(name, settings) for name in models]
    if not chosen:
        raise BakeoffError("name the models: --models, or EG_BAKEOFF_MODELS")
    cases = read_cases(cases_dir)
    try:
        transport = factory.connect(settings, {small.model for small, _ in chosen})
    except factory.Unusable as exc:
        raise BakeoffError(str(exc)) from exc
    run_id = clock().strftime("%Y%m%dT%H%M%SZ")
    ledger = Ledger(out / run_id / "ledger.sqlite", f"bakeoff-{run_id}", clock)
    rows, failed = [], None
    try:
        for small, large in chosen:
            print_(f"{small.model}: {len(cases)} cases")
            tracker = None if factory.elsewhere(settings) else Tracker(settings.country_iso)
            budget = Budget(policy.ceilings)
            rows.append(compare(transport, small, large, cases, ledger, tracker, budget))
    except BakeoffError as exc:
        failed = exc  # what the others did is kept, but nothing is chosen from a part
    finally:
        ledger.close()
    if failed is not None and not rows:
        raise failed
    best, why = rule.choose(rows) if failed is None else (None, f"Not finished: {failed}")
    doc = {
        "cases": [name for name, _ in cases],
        "rows": [r.model_dump(mode="json") for r in rows],
        "chosen": {"model": best.model, "think": best.think} if best else None,
        "why": why,
    }
    (out / f"{run_id}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    text = out / f"{run_id}.md"
    text.write_text(table(rows, why), encoding="utf-8", newline="\n")
    if failed is not None:
        raise BakeoffError(f"{failed} (what there is: {text})") from failed
    return text


__all__ = ["BakeoffError", "ask", "compare", "read_cases", "run", "table", "tiers"]
