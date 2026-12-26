"""`emissiongate policy test`: what a policy makes of made-up changes (ADR-0047).

A case says what a pull request changes and who accepts it, or what tags a resource has, and what
must come out. It runs the code the gate runs: the verdict, the rules for an acceptance and the
guardrails for a suggestion. Pure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from emissiongate.contracts import Intervention, Projection, Resource
from emissiongate.core import approval
from emissiongate.core.consumer import ConfigError, document
from emissiongate.core.policy import Policy
from emissiongate.core.policyfile import Name, Path, Strict, Team, User, Version, inside, told
from emissiongate.core.verdict import accepted_status, conclusion, coverage_gap, verdict

Status = Literal["pass", "pass_with_warning", "ack_required", "accepted", "not_evaluated"]
Kg = Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]


class Change(Strict):
    kg_co2e_yr: Kg | None = Field(None, description="Its change per year; none: no figure.")
    environment: Name | None = Field(None, description="Its tag; none: nobody can read it.")
    path: Path = "."


class Accepted(Strict):
    by: User
    reason: Annotated[str, Field(min_length=1, max_length=500)]
    teams: list[Team] = Field([])
    label: Literal["acknowledgement", "break-glass"] = "acknowledgement"


class Expect(Strict):
    status: Status | None = None
    check: Literal["success", "failure", "neutral"] | None = None
    suggestions: list[Intervention] | None = None  # those the guardrails leave


class Case(Strict):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    changes: list[Change] | None = None
    author: User | None = None
    accepted: Accepted | None = None
    tags: dict[Name, Annotated[str, Field(max_length=256)]] | None = None
    resource_id: Name = "a-resource"
    expect: Expect

    @model_validator(mode="after")
    def _one_question(self) -> Case:
        gate = self.changes is not None
        if gate == (self.tags is not None):
            raise ValueError("a case has `changes` or `tags`, not both")
        asked = (self.expect.status or self.expect.check, self.expect.suggestions is not None)
        if (bool(asked[0]), asked[1]) != (gate, not gate):
            raise ValueError("expect `status` or `check` of changes, and `suggestions` of tags")
        return self


class Cases(Strict):
    version: Version
    cases: Annotated[list[Case], Field(min_length=1, max_length=1000)]


@dataclass(frozen=True)
class Outcome:
    name: str
    wrong: tuple[str, ...]  # what came out instead; empty: as expected


def parse(raw: bytes) -> Cases:
    try:
        return Cases.model_validate(document(raw))
    except ValidationError as exc:
        raise ConfigError(told(exc)) from None


def _projection(number: int, change: Change) -> Projection:
    kg = change.kg_co2e_yr or 0.0
    return Projection(
        address=f"aws_instance.case_{number}",
        project=str(number),
        basis="observed",
        kg_co2e_yr_before=max(-kg, 0.0),
        kg_co2e_yr_after=max(kg, 0.0),
        kwh_yr_delta=0.0,
        usd_yr_delta=None,
        provenance=[],
        quantified=change.kg_co2e_yr is not None,
        environments=[change.environment] if change.environment else [],
        environments_known=change.environment is not None,
    )


def gate(case: Case, gate_cfg: dict) -> tuple[str, str, list[str]]:
    """(status, check, why an acceptance does not count)."""
    changes = case.changes or []
    rows = [_projection(i, c) for i, c in enumerate(changes)]
    dirs = {str(i): inside(c.path) for i, c in enumerate(changes)}
    prior = "not_evaluated" if coverage_gap(rows, gate_cfg) else "pass"
    status, _, _ = verdict(prior, rows, gate_cfg, dirs)
    why: list[str] = []
    if status == "ack_required" and case.accepted is not None:
        a = case.accepted
        claim = approval.Claim(a.by, a.reason, case.author or "", frozenset(a.teams))
        need = approval.needs(rows, gate_cfg, dirs)
        if a.label == "break-glass":
            glass = approval.BreakGlass.of(gate_cfg)
            if not approval.let_through(glass, claim, need.min_reason_chars):
                why = ["break-glass is not for them, or the reason is too short"]
        else:
            why = approval.problems(need, claim)
        if not why:
            status = accepted_status(prior)
    return status, conclusion(status, gate_cfg), why


def run(cases: Cases, policy: Policy, today: date) -> list[Outcome]:
    out = []
    for case in cases.cases:
        wrong = []
        if case.changes is not None:
            status, check, why = gate(case, policy.gate)
            because = f" ({'; '.join(why)})" if why else ""
            if case.expect.status not in (None, status):
                wrong.append(f"status is {status}, not {case.expect.status}{because}")
            if case.expect.check not in (None, check):
                wrong.append(f"check is {check}, not {case.expect.check}{because}")
        else:
            resource = Resource(
                resource_id=case.resource_id,
                tf_address=case.resource_id,
                kind="ec2_asg",
                region="eu-west-1",
                tags=case.tags or {},
            )
            found = policy.evaluate(resource, today)
            if set(found.allowed) != set(case.expect.suggestions or ()):
                because = ", ".join(found.blocked_by + found.suppressed_by)
                wrong.append(
                    f"suggestions are [{', '.join(found.allowed)}]"
                    + (f" ({because})" if because else "")
                )
        out.append(Outcome(case.name, tuple(wrong)))
    return out
