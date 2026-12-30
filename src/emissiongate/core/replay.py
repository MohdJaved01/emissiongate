"""Makes a stored result again from the facts it was made from (ADR-0053). Pure.

Exactly: the same facts, policy, prices and factors go through the same functions, so any
difference, however small, says that something was changed or that another version made it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from emissiongate.contracts import GateEvaluation, GateResult, RunInputs
from emissiongate.core import approval
from emissiongate.core.approval import Claim, Needs
from emissiongate.core.factors import Factors
from emissiongate.core.figures import Saving, figure, saving
from emissiongate.core.judge import Judged, accepted, judge
from emissiongate.core.prices import Prices
from emissiongate.core.verdict import conclusion

OTHER_LOADS = (
    "assumed figures were made with other loads than the configuration on the default "
    "branch has now; run the evaluation again to use those"
)


def evaluation(inputs: RunInputs, ev: GateEvaluation, factors: Factors, gate: dict) -> list[str]:
    """What differs between an evaluation and the one its facts give."""
    out = []
    prices = Prices.model_validate(inputs.prices) if inputs.prices is not None else None
    made = [figure(f, factors, gate, prices) for f in inputs.facts]
    stored = list(ev.result.projections)
    if [(p.project, p.address) for p in made] != [(p.project, p.address) for p in stored]:
        return ["the figures are not of the resources in the facts"]
    if ev.result.methodology_version != inputs.methodology_version:
        out.append("the methodology that the result names is not the one of its facts")
    out += [f"the figure of {a.address}" for a, b in zip(made, stored, strict=True) if a != b]
    of = {(p.project, p.address): p for p in made}
    facts = {s.ledger_event_id: s for s in inputs.savings}
    for g in ev.result.suggestions:
        fact = facts.get(g.ledger_event_id or -1)
        where = (g.project, g.address)
        if fact is None or (fact.project, fact.address) != where or where not in of:
            out.append(f"there are no facts for the suggestion {g.template} on {g.address}")
            continue
        shown = Saving(
            g.kg_co2e_yr_delta_vs_head,
            g.kg_co2e_yr_delta_low,
            g.kg_co2e_yr_delta_high,
            g.kg_co2e_yr_factors_low,
            g.kg_co2e_yr_factors_high,
        )
        if saving(fact, of[where], factors, gate) != shown:
            out.append(f"the figure of the suggestion {g.template} on {g.address}")
    again = judge(ev.result.model_copy(update={"projections": made}), gate, inputs.reason)
    out += _verdict(again.result, ev.result)
    if again.reason != ev.reason:
        out.append("why it was not evaluated")
    return out


def _whole(ev: GateEvaluation) -> bool:
    """Whether the evaluate step looked at all of it, whatever status it gives."""
    r = ev.result
    done = r.status != "not_evaluated" and ev.reason is None
    return done and not any(p.reason for p in r.projects)


def judged(ev: GateEvaluation, gate: dict) -> Judged:
    """The verdict publish gives with its own policy. Raises `ValueError` like `verdict`."""
    found = judge(ev.result, gate, ev.reason, _whole(ev))
    conclusion(found.result.status, gate)  # an invalid policy value fails here, not later
    return found


REMOVED = "[removed]"  # in place of a reason, in a copy without names (ADR-0054)


@dataclass
class _Said:
    """What the people in the ledger's events said, judged again by the policy."""

    by: str | None = None
    reason: str | None = None
    how: str | None = None
    not_enough: list[str] = field(default_factory=list)
    wrong: list[str] = field(default_factory=list)  # where the ledger says something else


def _people(events: list[dict], need: Needs, gate: dict, head_sha: str, removed: bool) -> _Said:
    out = _Said()
    for e in events:
        if e["kind"] == "fallback" and str(e["tool"]).endswith(".acceptance"):
            out.not_enough.append(approval.NO_ANSWER)
        if e["kind"] != "human_gate":
            continue
        d = e["detail"]
        by, reason = str(d.get("accepted_by") or d.get("not_accepted_from")), str(d.get("reason"))
        same = d.get("by_author")
        author = "" if same is None else by if same else f"not {by}"
        claim = Claim(by, reason, author, frozenset(str(d.get("teams") or "").split()))
        glass = d.get("gate") == "break-glass"
        said = str(d.get("problems") or "")
        if removed and reason == REMOVED:
            again = _without_reason(gate, need, claim, glass, said)
        else:
            again = approval.refusals(gate, need, claim, glass)
        if d.get("head_sha") != head_sha:
            out.wrong.append("someone accepted another commit")
        if "; ".join(again) != said or bool(d.get("accepted_by")) is bool(again):
            out.wrong.append("the policy does not judge an acceptance as the ledger says")
        if not again:
            out.by, out.reason, out.how = by, reason, "break_glass" if glass else "approval"
            out.not_enough = []
            break
        out.not_enough += again
    return out


def _without_reason(gate: dict, need: Needs, claim: Claim, glass: bool, said: str) -> list[str]:
    """The same where the reason was removed: everything else is judged again, and what the ledger
    says of the reason is taken from it."""
    easy = Needs(need.separation_of_duties, need.approvers, named=need.named)
    again = approval.refusals(gate, easy, claim, glass)
    if glass:
        return again or ([said] if said else [])
    return again + [x for x in approval.reason_problems(need, "") if x in said]


def publication(
    inputs: RunInputs,
    ev: GateEvaluation,
    result: GateResult,
    events: list[dict],
    gate: dict,
    published: bool,
    removed: bool = False,
) -> list[str]:
    """What differs between a result and the one its evaluation and policy give with what people
    said. `events`: all of the run's ledger. `published`: by a step of its own, which has only the
    evaluation to go by. `removed`: it is a copy without names."""
    found = judged(ev, gate) if published else judge(ev.result, gate, inputs.reason)
    said = _Said()
    if found.result.status == "ack_required":  # else nobody is asked
        need = approval.needs(list(found.result.projections), gate, found.dirs, inputs.platform)
        said = _people(events, need, gate, result.head_sha, removed)
    elif result.accepted_by:
        said.wrong.append("it was accepted, and nothing asked for that")
    elif any(e["kind"] == "human_gate" for e in events):
        said.wrong.append("the ledger has an acceptance, and nothing asked for that")
    again = accepted(found, said.by, said.reason, said.how, said.not_enough)
    again = again.model_copy(update={"data_origin": inputs.data_origin})
    out = said.wrong + _verdict(again, result)
    who = (again.accepted_by, again.accepted_reason, again.accepted_how, again.not_accepted)
    if who != (
        result.accepted_by,
        result.accepted_reason,
        result.accepted_how,
        result.not_accepted,
    ):
        out.append("who accepted it, or why nobody did, is not what the ledger says")
    if result.reason_code is None:
        again = again.model_copy(update={"reason_code": None})
    if not out and again != result:
        out.append("the result is not the one that was evaluated")
    return out


def _verdict(again: GateResult, stored: GateResult) -> list[str]:
    fields = {
        "status": "the status",
        "net_kg_co2e_yr": "the net change",
        "net_kg_co2e_yr_low": "the low end of the net change",
        "net_kg_co2e_yr_high": "the high end of the net change",
        "exceeded": "the rules that were exceeded",
    }
    if stored.reason_code is not None:  # 0.6 and earlier had none
        fields["reason_code"] = "the code of the reason"
    return [what for f, what in fields.items() if getattr(again, f) != getattr(stored, f)]


def notes(ev: GateEvaluation, other_loads: bool) -> list[str]:
    return [*ev.notes, *([OTHER_LOADS] if other_loads else [])]
