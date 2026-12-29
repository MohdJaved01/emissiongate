"""Whether a human accepted an increase, by the rules of the policy (ADR-0048, ADR-0049).

The platform says who accepted exactly this commit (THREAT_MODEL B4); `core/approval.py` says
whether that is enough. Every question and every answer is in the ledger, and an error is never a
yes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from emissiongate.core.approval import NO_ANSWER, BreakGlass, Claim, Needs, refusals
from emissiongate.core.ledger import Ledger
from emissiongate.tools.scm import Discussion, ScmError


@dataclass(frozen=True)
class Acceptance:
    by: str | None = None
    reason: str | None = None
    how: Literal["approval", "break_glass"] | None = None
    not_enough: list[str] = field(default_factory=list)  # why someone's acceptance does not count


def _claim(
    ledger: Ledger,
    scm: Discussion,
    pr: int,
    label: str,
    head_sha: str,
    need: Needs,
    state: str,
    enough: Callable[[Claim], bool],
) -> Claim | None:
    """Who accepted this commit with this label, their reason, and what the rules need to know."""
    author = _author(ledger, scm, pr, state) if need.named and need.separation_of_duties else ""

    def fits(who: str, why: str) -> bool:
        return enough(Claim(who, why, author, frozenset()))

    # Where a comment is all there is, several people may have written one.
    given = {"fits": fits} if need.named else {}
    by, reason = scm.acceptance(pr, label, head_sha=head_sha, **given)
    ledger.append(
        state=state,
        kind="tool_call",
        agent="reporter",
        tool=f"{scm.kind}.acceptance",
        detail={
            "label": label,
            "head_sha": head_sha,
            "found": bool(by),
            "reason_found": bool(reason),
        },
    )
    if not (by and reason):
        return None
    if need.separation_of_duties and not need.named:
        author = _author(ledger, scm, pr, state)
    teams = set()
    for team in need.teams:
        member = scm.member(team, by)
        ledger.append(
            state=state,
            kind="tool_call",
            agent="reporter",
            tool=f"{scm.kind}.member",
            detail={"team": team, "login": by, "member": member},
        )
        if member:
            teams.add(team)
    return Claim(by, reason, author, frozenset(teams))


def _author(ledger: Ledger, scm: Discussion, pr: int, state: str) -> str:
    author = scm.pull(pr).author
    ledger.append(
        state=state,
        kind="tool_call",
        agent="reporter",
        tool=f"{scm.kind}.pull",
        detail={"pr": pr, "author_known": bool(author)},
    )
    return author


def accept(
    ledger: Ledger,
    scm: Discussion,
    pr: int,
    gate_cfg: dict,
    need: Needs,
    head_sha: str,
    net: float,
    state: str,
) -> Acceptance:
    """The acceptance of exactly `head_sha`, or why there is none. Errors fail closed."""
    not_enough: list[str] = []
    glass = BreakGlass.of(gate_cfg)
    asked: list[tuple[str, Needs, bool]] = [(gate_cfg["ack_label"], need, False)]
    if glass.usable(need.named):
        asked.append((glass.label, Needs(approvers=(glass.group,), named=need.named), True))
    for label, wanted, is_glass in asked:

        def enough(claim: Claim, is_glass: bool = is_glass) -> bool:
            return not refusals(gate_cfg, need, claim, is_glass)

        try:
            claim = _claim(ledger, scm, pr, label, head_sha, wanted, state, enough)
        except ScmError as exc:
            ledger.append(
                state=state,
                kind="fallback",
                agent="reporter",
                tool=f"{scm.kind}.acceptance",
                detail={"label": label, "reason": str(exc)[:300], "code": exc.code},
            )
            not_enough.append(NO_ANSWER)
            continue
        if claim is None:
            continue
        wrong = refusals(gate_cfg, need, claim, is_glass)
        ledger.append(
            state=state if wrong else "ACCEPTED",
            kind="human_gate",
            detail={
                "gate": "break-glass" if is_glass else "carbon acknowledgement",
                "accepted_by" if not wrong else "not_accepted_from": claim.by,
                "reason": claim.reason,
                # What the rules were asked with, so that a replay can ask them again (ADR-0053).
                "by_author": claim.by.casefold() == claim.author.casefold()
                if claim.author
                else None,
                "teams": " ".join(sorted(claim.teams)),
                "head_sha": head_sha,
                "net_kg_co2e_yr": net,
                "problems": "; ".join(wrong),
            },
        )
        if not wrong:
            how = "break_glass" if is_glass else "approval"
            return Acceptance(claim.by, claim.reason, how, [])  # type: ignore[arg-type]
        not_enough += wrong
    return Acceptance(not_enough=not_enough)
