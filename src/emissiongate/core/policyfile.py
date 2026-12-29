"""The schemas of `policy.yaml` and `suppressions.yaml`, and the parts `config.yml` shares with them
(ADR-0047). An unknown key, a wrong type or a value out of range is an error in all of them. Pure.
"""

from __future__ import annotations

import posixpath
from datetime import date
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from emissiongate.contracts import Intervention
from emissiongate.core.projection import hours_per_year


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def told(exc: ValidationError) -> str:
    """Every problem, each with the key it is in."""
    found = [
        ".".join(str(p) for p in e["loc"]) + ": " + e["msg"].removeprefix("Value error, ")
        for e in exc.errors()
    ]
    return "; ".join(x.removeprefix(": ") for x in found[:20])


def _weekly(times: list[str]) -> list[str]:
    on, off = times
    hours_per_year([(on, "", 1), (off, "", 0)])  # raises unless one weekly on and off time
    return times


def inside(path: str) -> str:
    """A path as git writes it, from the top of the repository; "" is the top."""
    clean = posixpath.normpath(path)
    if path.startswith("/") or "\\" in path or ":" in path or clean.split("/")[0] == "..":
        raise ValueError("it must be a path inside the repository, with `/`")
    return "" if clean == "." else clean


def _whole_number(value: Any) -> Any:
    if isinstance(value, bool):  # True equals 1 in Python, and `version: yes` is no version
        raise ValueError("it must be the number 1")
    return value


def _iso(value: Any) -> Any:
    """A date that was written out as text, as in the merged file of a run."""
    return date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else value


Version = Annotated[Literal[1], BeforeValidator(_whole_number)]
Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
KgPerYear = Annotated[float, Field(ge=0, le=1e12, allow_inf_nan=False)]
Name = Annotated[str, Field(min_length=1, max_length=256)]
Path = Annotated[
    str,
    Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f\x7f]+$"),
    AfterValidator(lambda p: inside(p) or "."),
]
User = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")]
Team = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")]
Label = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}$")]
Ticket = Annotated[str, Field(pattern=r"^[A-Za-z0-9_/-]*#[A-Za-z0-9_/-]*$", max_length=50)]


def _trimmed(value: str) -> str:
    """As the tag it is compared with, or a rule would never match."""
    if not value.strip():
        raise ValueError("it is empty")
    return value.strip()


def _directory(path: str) -> str:
    if set(path) & set("*?["):
        raise ValueError("it must be a directory, which covers all below it, not a pattern")
    return path


Environment = Annotated[Name, AfterValidator(_trimmed)]
Directory = Annotated[Path, AfterValidator(_directory)]


class Approvers(Strict):
    """One of these must be the person who accepts."""

    users: list[User] = Field(
        [], description="User names on GitHub or GitLab, account IDs on Azure DevOps or Bitbucket."
    )
    teams: list[Team] = Field(
        [], description="Short names of teams in the repository's organisation."
    )

    @model_validator(mode="after")
    def _someone(self) -> Approvers:
        if not self.users and not self.teams:
            raise ValueError("it names nobody, so nobody could accept")
        return self


class Approval(Strict):
    """What an acceptance must meet, beyond write access and a review on the last commit."""

    separation_of_duties: bool | None = Field(
        None, description="Whoever accepts must not be the author of the pull request."
    )
    approvers: Approvers | None = Field(
        None, description="Who can accept. Without it: whoever has write access."
    )
    min_reason_chars: Annotated[int, Field(ge=1, le=500)] | None = Field(
        None, description="How long the reason must be."
    )
    ticket: Ticket | None = Field(
        None, description="A ticket the reason must name; `#` is a number, as in `OPS-#`."
    )


class Rule(Strict):
    """Stricter for some environments, some directories, or both. Rules only add up."""

    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,49}$")] = Field(
        description=(
            "What the comment calls it. The same name as a default rule replaces that one, but "
            "never a rule of the organisation."
        )
    )
    environments: Annotated[list[Environment], Field(min_length=1)] | None = Field(
        None, description="Values of the `Environment` tag, in any case."
    )
    paths: Annotated[list[Directory], Field(min_length=1)] | None = Field(
        None, description="Directories of projects, with all below them; `.` is everything."
    )
    warn_kg_co2e_yr: KgPerYear | None = Field(
        None, description="Net change of what the rule covers that adds a warning, kgCO2e a year."
    )
    ack_kg_co2e_yr: KgPerYear | None = Field(
        None, description="Net change of what the rule covers that needs an acknowledgement."
    )
    approval: Approval | None = Field(
        None, description="Asked, besides the rest, of whoever accepts what the rule covers."
    )

    @model_validator(mode="after")
    def _says_something(self) -> Rule:
        if self.environments is None and self.paths is None:
            raise ValueError("a rule needs `environments` or `paths`")
        if (self.warn_kg_co2e_yr, self.ack_kg_co2e_yr, self.approval) == (None, None, None):
            raise ValueError("a rule needs a threshold or an `approval`")
        warn, ack = self.warn_kg_co2e_yr, self.ack_kg_co2e_yr
        if warn is not None and ack is not None and warn > ack:
            raise ValueError("warn_kg_co2e_yr is above ack_kg_co2e_yr")
        return self


class BreakGlass(Strict):
    """Who may let an increase through in an incident. Off until someone is named."""

    label: Label = Field("eg/break-glass", description="The label that says it is an incident.")
    users: list[User] = Field(
        [], description="User names on GitHub or GitLab, account IDs on Azure DevOps or Bitbucket."
    )
    teams: list[Team] = Field(
        [], description="Short names of teams in the repository's organisation."
    )


class Gate(Strict):
    """The pull-request gate (docs/GATE.md)."""

    warn_kg_co2e_yr: KgPerYear | None = Field(
        None, description="Net change that adds a warning, kgCO2e a year."
    )
    ack_kg_co2e_yr: KgPerYear | None = Field(
        None, description="Net change that needs a human's acknowledgement, kgCO2e a year."
    )
    ack_label: Label | None = Field(
        None, description="The label that, with a review, acknowledges an increase."
    )
    not_evaluated_conclusion: Literal["failure", "neutral"] | None = Field(
        None,
        description="The check when a change is not evaluated. GitHub counts neutral as passing.",
    )
    min_coverage: Share | None = Field(
        None,
        description="Share of the changed resources of a kind the gate can measure that must have "
        "a figure. Below it the change counts as not evaluated.",
    )
    assumed_utilisation_band: Annotated[list[Share], Field(min_length=2, max_length=2)] | None = (
        Field(None, description="Lowest and highest load assumed for a resource without telemetry.")
    )
    assumed_gpu_utilisation: Share | None = Field(
        None, description="GPU load assumed for a resource without telemetry."
    )
    max_suggestions: Annotated[int, Field(ge=0, le=20)] | None = Field(
        None, description="The most suggestions in one comment. 0: none."
    )
    assumed_schedule: (
        Annotated[
            list[Annotated[str, Field(max_length=100)]],
            Field(min_length=2, max_length=2),
            AfterValidator(_weekly),
        ]
        | None
    ) = Field(None, description="On and off time, as weekly cron, of a suggested schedule.")
    approval: Approval | None = Field(None, description="Asked of every acceptance.")
    rules: Annotated[list[Rule], Field(max_length=50)] | None = Field(
        None, description="Stricter thresholds or approvals for a part of a pull request."
    )
    break_glass: BreakGlass | None = Field(
        None, description="Who may let an increase through in an incident. Without it: nobody."
    )

    @model_validator(mode="after")
    def _holds_together(self) -> Gate:
        band = self.assumed_utilisation_band
        if band and band[0] >= band[1]:  # an assumed figure is always a range (invariant 14)
            raise ValueError("assumed_utilisation_band: the first load must be the lower one")
        names = [r.name for r in self.rules or ()]
        if twice := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"rules: two have the name {twice[0]!r}")
        return self


class ProtectedTag(Strict):
    """Resources with this tag get no suggestion, or only some. They are still measured."""

    key: Name = Field(description="The name of the tag.")
    values: Annotated[list[Name], Field(min_length=1)] = Field(description="Any of these values.")
    action: Literal["refuse", "restrict"] = Field(
        description="`refuse`: no suggestion at all. `restrict`: only `allow_interventions`."
    )
    allow_interventions: list[Intervention] = Field(
        [], description="With `restrict`: what may be suggested."
    )
    forbid: list[Literal["expiration", "deletion"]] = Field(
        [], description="What the sweep may never propose for stored data."
    )


class Suppression(Strict):
    """A suggestion that is not wanted, until a date."""

    resource_id: Name = Field(description="The resource's address in the code.")
    intervention: Intervention | Literal["*"] = Field(
        description="The kind of suggestion, or `*` for all."
    )
    owner: Annotated[str, Field(min_length=1, max_length=100)] = Field(
        description="The person or team that answers for it."
    )
    reason: Annotated[str, Field(min_length=1, max_length=500)] = Field(description="Why.")
    until: Annotated[date, BeforeValidator(_iso)] = Field(description="The last day it applies.")
    label: Literal["eg/false-positive", "eg/needs-context", "eg/wrong-fix"] | None = Field(
        None, description="What was wrong with it, for your own overview."
    )
    source_pr: Annotated[str, Field(max_length=500)] | None = Field(
        None, description="Where it was decided, for example a pull request's address."
    )


class SuppressionsFile(Strict):
    """`suppressions.yaml`: suggestions that are not wanted, until a date."""

    version: Version
    suppressions: list[Suppression]


class Thresholds(Strict):
    """When the sweep finds something."""

    lookback_days: Annotated[int, Field(ge=1, le=366)]
    min_datapoints: Annotated[int, Field(ge=1)]
    idle_cpu_p95: Share
    idle_gpu_avg: Share
    rightsize_target_p95_max: Share
    schedule_max_active_share: Share
    weekly_pattern_min_regularity: Share
    schedule_min_mask_coverage: Share
    min_saving_kg_co2e_yr: KgPerYear
    time_shift_allowed_window: Annotated[
        str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9]$")
    ]


Ceiling = Annotated[int, Field(ge=0, le=10**9)]


class Ceilings(Strict):
    max_prs_per_run: Ceiling
    max_repair_attempts: Annotated[int, Field(ge=1, le=3)]  # invariant 7
    max_llm_calls_per_run: Ceiling
    max_tokens_per_run: Ceiling
    max_wall_seconds: Annotated[int, Field(ge=1, le=10**9)]


class Llm(Strict):
    """What the sweep may ask a model with. The gate never does."""

    providers: list[Literal["ollama", "openai_compat"]] = Field(
        ["ollama"],
        description="Empty: no model at all. `openai_compat`: an endpoint of your company, whose "
        "host has to be in `hosts`.",
    )
    hosts: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9.:_-]{1,253}$")]] = Field(
        ["localhost", "127.0.0.1", "::1"],
        description="Where prompts may go. Another machine sees resource names and tags.",
    )


def _zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):  # OSError: a directory, for example `Europe`
        raise ValueError(f"{name!r} is not a time zone, as in Europe/Berlin") from None
    return name


TimeOfDay = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class QuietHours(Strict):
    """A time of the week in which the sweep opens nothing."""

    time_zone: Annotated[Name, AfterValidator(_zone)] = Field(
        "UTC", description="Whose clock, as in `Europe/Berlin`."
    )
    days: Annotated[list[Day], Field(min_length=1)] = Field(
        ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], description="The days it starts on."
    )
    start: TimeOfDay = Field(description='In quotes, as in `"18:00"`.')
    end: TimeOfDay = Field(
        description="Before `start`, it is on the next day. The same as `start`: a whole day."
    )


class Sweep(Strict):
    """The pull requests that the sweep opens (docs/SWEEP.md)."""

    pull_requests: bool = Field(
        False,
        description="Whether `emissiongate deliver` may open them. A repository has to allow it in "
        "its own file, and an organisation's `false` stops it everywhere.",
    )
    max_open: Annotated[int, Field(ge=0, le=100)] = Field(
        3, description="How many may be open at one time. The lower of two files counts."
    )
    max_per_week: Annotated[int, Field(ge=0, le=100)] = Field(
        5, description="How many may be opened in seven days. The lower of two files counts."
    )
    quiet_hours: Annotated[list[QuietHours], Field(max_length=20)] = Field(
        [], description="When none is opened. Those of an organisation and a repository add up."
    )


GATE_KEYS = (  # without a default in the code: a whole file must say them
    "warn_kg_co2e_yr",
    "ack_kg_co2e_yr",
    "ack_label",
    "assumed_utilisation_band",
    "assumed_gpu_utilisation",
    "max_suggestions",
    "assumed_schedule",
)


class PolicyFile(Strict):
    """`policy.yaml`: every guardrail and ceiling. A file that replaces it must say all of them."""

    version: Version
    required_tags: list[Name]
    missing_required_tag: Literal["protect"]  # fail closed (invariant 6)
    protected_tags: list[ProtectedTag]
    schedule_allowed_environments: list[Name]
    advisory_only: list[Literal["region_shift", "decommission"]]
    thresholds: Thresholds
    ceilings: Ceilings
    gate: Gate | None = None  # a sweep alone needs none
    llm: Llm = Llm()
    sweep: Sweep = Sweep()

    @model_validator(mode="after")
    def _nothing_left_open(self) -> PolicyFile:
        if set(self.advisory_only) != {"region_shift", "decommission"}:
            raise ValueError("advisory_only: region_shift and decommission are always advisory")
        if self.gate is not None:
            gaps = [k for k in GATE_KEYS if getattr(self.gate, k) is None]
            if gaps:
                raise ValueError(f"gate: missing {', '.join(gaps)}")
        return self
