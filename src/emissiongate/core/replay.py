"""Makes a stored result again from the facts it was made from (ADR-0053). Pure.

Exactly: the same facts, policy, prices and factors go through the same functions, so any
difference, however small, says that something was changed or that another version made it.
"""

from __future__ import annotations

from emissiongate.contracts import GateEvaluation, GateResult, RunInputs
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


def publication(
    inputs: RunInputs, ev: GateEvaluation, result: GateResult, gates: list[dict], gate: dict
) -> list[str]:
    """What differs between a published result and the one its evaluation, policy and recorded
    acceptances give. `gates`: the details of the ledger's `human_gate` events."""
    found = judged(ev, gate)
    again = accepted(
        found, result.accepted_by, result.accepted_reason, result.accepted_how, result.not_accepted
    ).model_copy(update={"data_origin": inputs.data_origin})
    out = _verdict(again, result)
    if not out and again != result:
        out.append("the result is not the one that was evaluated")
    if result.accepted_by and found.result.status != "ack_required":
        out.append("it was accepted, and nothing asked for that")
    if result.accepted_by and not any(
        g.get("accepted_by") == result.accepted_by
        and g.get("head_sha") == result.head_sha
        and g.get("reason") == (result.accepted_reason or "")[:500]
        and (g.get("gate") == "break-glass") is (result.accepted_how == "break_glass")
        for g in gates
    ):
        out.append("the ledger has no such acceptance")
    return out


def _verdict(again: GateResult, stored: GateResult) -> list[str]:
    fields = {
        "status": "the status",
        "net_kg_co2e_yr": "the net change",
        "net_kg_co2e_yr_low": "the low end of the net change",
        "net_kg_co2e_yr_high": "the high end of the net change",
        "exceeded": "the rules that were exceeded",
    }
    return [what for f, what in fields.items() if getattr(again, f) != getattr(stored, f)]


def notes(ev: GateEvaluation, other_loads: bool) -> list[str]:
    return [*ev.notes, *([OTHER_LOADS] if other_loads else [])]
