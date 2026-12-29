"""Stricter rules for a part of a pull request, and who may accept an increase (ADR-0047 to 0049).

A rule covers the resources of some environments, of some directories, or of both. It can have its
own thresholds, and ask more of whoever accepts. Rules only add up: what one asks, another cannot
take back. A resource whose environment or directory is not known is covered by every rule, but
what it saves is not set against the others: it may not belong there. Pure.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from emissiongate.contracts import GateResult, Platform, Projection, RuleExceeded

ACK = "ack_kg_co2e_yr"
WARN = "warn_kg_co2e_yr"
# These cannot be asked whether somebody else may push, so only named people count (ADR-0073).
NAMED_ONLY: frozenset[Platform] = frozenset({"azure", "bitbucket"})
Dirs = Mapping[str, str | None]  # by project: its directory; "" is the top, None is not known


@dataclass(frozen=True)
class Group:
    """One of these people must accept."""

    users: tuple[str, ...] = ()
    teams: tuple[str, ...] = ()

    def has(self, login: str, teams: Collection[str]) -> bool:
        return login.casefold() in {u.casefold() for u in self.users} or any(
            t in teams for t in self.teams
        )

    def __str__(self) -> str:
        named = [f"the user `{u}`" for u in self.users] + [f"the team `{t}`" for t in self.teams]
        return " or ".join(named)


@dataclass(frozen=True)
class Needs:
    """What an acceptance must meet, over all the rules that apply."""

    separation_of_duties: bool = False
    approvers: tuple[Group, ...] = ()  # someone in each of them: the same person
    min_reason_chars: int = 1
    tickets: tuple[str, ...] = ()
    named: bool = False  # they must be named themselves, and somebody must be

    @property
    def users(self) -> tuple[str, ...]:
        """Those who are named in each group."""
        each = [{u.casefold() for u in g.users} for g in self.approvers]
        first = dict.fromkeys(u.casefold() for u in self.approvers[0].users) if each else {}
        return tuple(u for u in first if all(u in users for users in each))

    @property
    def teams(self) -> tuple[str, ...]:
        """Those to ask the platform about."""
        if self.named:
            return ()
        return tuple(dict.fromkeys(t for g in self.approvers for t in g.teams))


@dataclass(frozen=True)
class Claim:
    """Who says they accept, as the platform confirmed it."""

    by: str
    reason: str
    author: str  # of the pull request; "" if not known
    teams: frozenset[str]  # of those that were asked about, the ones they are in


@dataclass(frozen=True)
class BreakGlass:
    """Who may let an increase through in an incident, without the rules above."""

    label: str = ""
    users: tuple[str, ...] = ()
    teams: tuple[str, ...] = ()

    @classmethod
    def of(cls, gate_cfg: Mapping) -> BreakGlass:
        raw = gate_cfg.get("break_glass") or {}
        return cls(
            raw.get("label", ""), tuple(raw.get("users") or ()), tuple(raw.get("teams") or ())
        )

    @property
    def group(self) -> Group:
        return Group(self.users, self.teams)

    @property
    def on(self) -> bool:
        return bool(self.label and (self.users or self.teams))

    def usable(self, named: bool) -> bool:
        """Whether there is somebody who can use it. `named`: teams do not count there."""
        return self.on and bool(self.users or not named)


def directories(result: GateResult) -> dict[str, str | None]:
    """Where each project of a result is. A plan made elsewhere does not say."""
    here = result.plan_source == "sandbox"
    if not result.projects:
        return {"": "" if here else None}
    return {p.name: p.dir if here or p.dir else None for p in result.projects}


def _under(folder: str, path: str) -> bool:
    return path in ("", ".") or folder == path or folder.startswith(f"{path}/")


def _covers(rule: Mapping, p: Projection, dirs: Dirs) -> tuple[bool, bool]:
    """(whether the rule covers the resource, whether that is sure)."""
    sure = True
    if names := {str(e).casefold() for e in rule.get("environments") or ()}:
        if not any(e.casefold() in names for e in p.environments):
            if p.environments_known:
                return False, True
            sure = False
        elif not p.environments_known or len({e.casefold() for e in p.environments}) > 1:
            sure = False  # some of its instances may be of another environment
    if paths := rule.get("paths") or ():
        folder = dirs.get(p.project)
        if folder is None:
            sure = sure and any(x in ("", ".") for x in paths)
        elif not any(_under(folder, x) for x in paths):
            return False, True
    return True, sure


def _net(rule: Mapping, projections: Sequence[Projection], dirs: Dirs) -> float:
    net = 0.0
    for p in projections:
        covered, sure = _covers(rule, p, dirs)
        if p.quantified and covered:
            delta = p.kg_co2e_yr_after - p.kg_co2e_yr_before
            net += delta if sure else max(delta, 0.0)
    return net


def exceeded(
    projections: Sequence[Projection], gate_cfg: Mapping, dirs: Dirs, key: str = ACK
) -> list[RuleExceeded]:
    """The rules whose own threshold the resources they cover reach."""
    out = []
    for rule in gate_cfg.get("rules") or ():
        if rule.get(key) is None:
            continue
        net = _net(rule, projections, dirs)
        if net > 0 and net >= float(rule[key]):  # 0: any increase
            out.append(
                RuleExceeded(
                    rule=rule["name"], net_kg_co2e_yr=net, threshold_kg_co2e_yr=float(rule[key])
                )
            )
    return out


def reached(
    status: str, projections: Sequence[Projection], gate_cfg: Mapping, dirs: Dirs
) -> list[RuleExceeded]:
    """The rules to name beside a status: those that ask for an acceptance, or that only warn."""
    return exceeded(projections, gate_cfg, dirs, WARN if status == "pass_with_warning" else ACK)


def _once(groups: Sequence[Group]) -> tuple[Group, ...]:
    """Each group once. GitHub does not tell Sam from sam."""
    out: dict[tuple, Group] = {}
    for g in groups:
        out.setdefault((tuple(u.casefold() for u in g.users), g.teams), g)
    return tuple(out.values())


def needs(
    projections: Sequence[Projection], gate_cfg: Mapping, dirs: Dirs, platform: Platform = "github"
) -> Needs:
    """What the policy asks of whoever accepts: always, and for each rule with a resource that
    grows."""
    asked = [gate_cfg.get("approval") or {}]
    for rule in gate_cfg.get("rules") or ():
        grows = any(
            p.quantified and p.kg_co2e_yr_after > p.kg_co2e_yr_before and _covers(rule, p, dirs)[0]
            for p in projections
        )
        if grows:
            asked.append(rule.get("approval") or {})
    groups = [
        Group(tuple(g.get("users") or ()), tuple(g.get("teams") or ()))
        for a in asked
        if (g := a.get("approvers"))
    ]
    return Needs(
        separation_of_duties=any(a.get("separation_of_duties") for a in asked),
        approvers=_once(groups),
        min_reason_chars=max([1, *(int(a.get("min_reason_chars") or 1) for a in asked)]),
        tickets=tuple(dict.fromkeys(a["ticket"] for a in asked if a.get("ticket"))),
        named=platform in NAMED_ONLY,
    )


def _has_ticket(reason: str, form: str) -> bool:
    """`#` in the form stands for a number. No regular expression comes from a file."""
    pattern = "[0-9]+".join(re.escape(part) for part in form.split("#"))
    return re.search(rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])", reason) is not None


_NO_USERS = "the policy names no `users` as `approvers`"
_OTHER = "someone other than the author must accept it"


def _long_enough(reason: str, chars: int) -> bool:
    return len(" ".join(reason.split())) >= chars


def _length(n: int) -> str:
    return f"the reason must have at least {n} character{'s' if n != 1 else ''}"


def problems(need: Needs, claim: Claim) -> list[str]:
    """Why this acceptance does not count; none if it does."""
    out = []
    if need.separation_of_duties:
        if not claim.author:
            out.append("the author is not known")
        elif claim.by.casefold() == claim.author.casefold():
            out.append(_OTHER)
    if need.named and claim.by.casefold() not in need.users:
        out.append(f"the policy does not name the user `{claim.by}` as somebody who may")
    for group in need.approvers:
        if not need.named and not group.has(claim.by, claim.teams):
            out.append(f"only {group} can accept it")
    return out + reason_problems(need, claim.reason)


def reason_problems(need: Needs, reason: str) -> list[str]:
    """Those of `problems` that are about the reason alone."""
    out = []
    if not _long_enough(reason, need.min_reason_chars):
        out.append(_length(need.min_reason_chars))
    return out + [
        f"the reason must name a ticket like `{t}`"
        for t in need.tickets
        if not _has_ticket(reason, t)
    ]


def describe(need: Needs) -> list[str]:
    """What is asked beyond write access and a reason, in words."""
    out = [_OTHER] if need.separation_of_duties else []
    if need.named and not need.users:
        why = "no account is among the `users` of every rule that applies"
        out.append(f"nobody can accept it, because {why if need.approvers else _NO_USERS}")
    elif need.named:
        out.append(f"only {Group(need.users)} can accept it")
    else:
        out += [f"only {g} can accept it" for g in need.approvers]
    if need.min_reason_chars > 1:
        out.append(_length(need.min_reason_chars))
    return out + [f"the reason must name a ticket like `{t}`" for t in need.tickets]


NO_ANSWER = "the platform did not answer who accepted, or whether they may"
_GLASS = "break-glass is for the people the policy names, with a full reason"


def refusals(gate_cfg: Mapping, need: Needs, claim: Claim, is_glass: bool) -> list[str]:
    """Why this does not let the increase through, by the ordinary label or by break-glass; none
    if it does. The gate and a replay both ask here."""
    if not is_glass:
        return problems(need, claim)
    through = let_through(BreakGlass.of(gate_cfg), claim, need.min_reason_chars)
    return [] if through else [_GLASS]


def let_through(bg: BreakGlass, claim: Claim, min_reason_chars: int) -> bool:
    """Whether break-glass applies: a person it names, with a reason."""
    return (
        bg.on
        and bg.group.has(claim.by, claim.teams)
        and _long_enough(claim.reason, min_reason_chars)
    )
