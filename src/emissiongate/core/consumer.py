"""A consumer's configuration: `.emissiongate/config.yml`, or an organisation's defaults (ADR-0033).

One strict schema for both. A file says only what differs from the defaults below it: the package,
then the organisation, then the repository. An unknown key, a wrong type or a value out of range is
an error, never a default: a misspelt threshold must not leave a weaker one in force. Lists of tags
that protect a resource only ever grow. Pure.
"""

from __future__ import annotations

import copy
import json
import posixpath
import re
from dataclasses import dataclass, replace
from typing import Annotated, Any

import yaml
from pydantic import Field, ValidationError, model_validator

from emissiongate.core.policy import Policy, PolicyError
from emissiongate.core.policyfile import (
    Gate,
    KgPerYear,
    Name,
    Path,
    PolicyFile,
    ProtectedTag,
    Strict,
    Suppression,
    SuppressionsFile,
    Sweep,
    Version,
    inside,
    told,
)
from emissiongate.core.projects import Project, label

NAMES = ("config.yml", "config.yaml")  # only the first is read; the second is refused by name
MAX_BYTES = 256 * 1024
SCHEMA_ROOT = (
    "https://raw.githubusercontent.com/MohdJaved01/emissiongate/main/src/emissiongate/data"
)


class ConfigError(PolicyError):
    """A configuration this version refuses."""


VarFile = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f\x7f]+$")]


class ProjectConfig(Strict):
    """A directory that is planned on its own."""

    dir: Path = Field(description="From the top of the repository; `.` is the top.")
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,99}$")] | None = Field(
        None, description="What the comment calls it. Without it: the directory and workspace."
    )
    workspace: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,89}$")] | None = Field(
        None, description="The OpenTofu workspace, for code that uses `terraform.workspace`."
    )
    var_files: list[VarFile] = Field(
        [], description="Variable files for `-var-file`, in order, as paths from `dir`."
    )

    def project(self) -> Project:
        folder = inside(self.dir)
        files = tuple(inside(posixpath.join(folder, f)) for f in self.var_files)
        for name in files:
            if not name.endswith((".tfvars", ".tfvars.json")):
                raise ValueError(f"{name[:100]} is not a .tfvars or .tfvars.json file")
        found = Project(folder, self.name or "", self.workspace, files)
        return replace(found, name=found.name or label(found))


class Limits(Strict):
    """How far a repository may raise a threshold. Without it: not above the organisation's own."""

    warn_kg_co2e_yr: KgPerYear | None = Field(
        None, description="The highest `gate.warn_kg_co2e_yr` in a repository's file."
    )
    ack_kg_co2e_yr: KgPerYear | None = Field(
        None, description="The highest `gate.ack_kg_co2e_yr` in a repository's file."
    )


class ConsumerConfig(Strict):
    """EmissionGate configuration. Every key but `version` is optional."""

    version: Version = Field(description="The version of this format. Always 1, and always there.")
    gate: Gate = Field(Gate(), description="How the check is decided.")
    sweep: Sweep = Field(Sweep(), description="What the sweep may open as pull requests.")
    limits: Limits | None = Field(
        None,
        description="The highest thresholds a repository may set. Only in an organisation's file.",
    )
    schedule_allowed_environments: list[Name] | None = Field(
        None, description="Environment tags where a schedule may be suggested. Replaces the list."
    )
    required_tags: list[Name] = Field(
        [], description="Tags a resource must have, or it is protected. Added to the defaults."
    )
    protected_tags: list[ProtectedTag] = Field(
        [], description="Resources never, or only partly, touched. Added to the defaults."
    )
    suppressions: list[Suppression] = Field([], description="Added to the defaults.")
    projects: Annotated[list[ProjectConfig], Field(max_length=200)] = Field(
        [],
        description="The root modules of this repository. Without it, they are found. Only in a "
        "repository's own file.",
    )

    @model_validator(mode="after")
    def _projects_differ(self) -> ConsumerConfig:
        found = [p.project() for p in self.projects]
        names = [p.stem for p in found]  # `a/b` and `a-b` would have the same plan file
        twice = [p.name for p in found if names.count(p.stem) > 1]
        if twice:
            raise ValueError(f"projects: two have the name {twice[-1]!r}; give them a `name`")
        return self


class _Loader(yaml.SafeLoader):
    """Plain YAML: no aliases (they can expand without end) and no key given twice."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise ConfigError("it uses a YAML alias (`*name`), which is not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> dict:
        seen = set()
        for k, _ in node.value:
            key = self.construct_object(k, deep=True)
            if key in seen:
                raise ConfigError(f"it names {str(key)!r} twice")
            seen.add(key)
        return super().construct_mapping(node, deep)


_DECIMAL = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][-+]?[0-9]+)?")


def _decimal(loader: _Loader, node: yaml.ScalarNode) -> int | float:
    """YAML 1.1 reads 0250 as 168 and 4:10 as 250. Nobody writes a threshold that way on purpose."""
    if not _DECIMAL.fullmatch(node.value):
        raise ConfigError(
            f"line {node.start_mark.line + 1}: {node.value[:40]!r} is not a plain number; "
            "a time or a text needs quotes"
        )
    return int(node.value) if re.fullmatch(r"-?[0-9]{1,18}", node.value) else float(node.value)


for _tag in ("int", "float"):
    _Loader.add_constructor(f"tag:yaml.org,2002:{_tag}", _decimal)


def _empty(value: Any, where: str = "") -> list[str]:
    """Keys that are there without a value: a threshold someone meant to fill in."""
    if value is None:
        return [where]
    items = value.items() if isinstance(value, dict) else ()
    items = enumerate(value) if isinstance(value, list) else items
    return [x for k, v in items for x in _empty(v, f"{where}.{k}".lstrip("."))]


def document(raw: bytes) -> dict:
    """The mapping in a file, read strictly, or `ConfigError`."""
    if len(raw) > MAX_BYTES:
        raise ConfigError(f"it is larger than {MAX_BYTES >> 10} KiB")
    try:
        doc = yaml.load(raw.decode("utf-8"), Loader=_Loader)  # noqa: S506 a SafeLoader
    except UnicodeDecodeError:
        raise ConfigError("it is not UTF-8 text") from None
    except yaml.MarkedYAMLError as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark else "?"
        raise ConfigError(f"it is not valid YAML (line {line}: {exc.problem})") from None
    except ConfigError:
        raise
    except ValueError as exc:  # for example the date 2027-02-30
        raise ConfigError(f"it has a value that does not exist ({exc})") from None
    except (yaml.YAMLError, RecursionError, KeyError, AttributeError, TypeError):
        raise ConfigError("it is not valid YAML") from None
    if not isinstance(doc, dict):
        raise ConfigError("it is not a mapping; it must at least say `version: 1`")
    if empty := _empty(doc):
        raise ConfigError("; ".join(f"{k}: it has no value" for k in empty[:20]))
    return doc


@dataclass(frozen=True)
class Renamed:
    """A key that has another name now. The old one is read, with a warning, until a version."""

    old: str  # with its place: `gate.max_suggestions`
    new: str
    until: str


RENAMED: tuple[Renamed, ...] = ()  # none so far (ADR-0063)


def _rename(doc: dict, table: tuple[Renamed, ...]) -> tuple[str, ...]:
    """Put each value under its new name, in `doc`, and say so. Both names at once are an error:
    which of them someone meant is not ours to guess."""
    out = []
    for x in table:
        (*where, old), (*to, new) = x.old.split("."), x.new.split(".")
        at: Any = doc
        for key in where:
            at = at.get(key) if isinstance(at, dict) else None
        if not isinstance(at, dict) or old not in at:
            continue
        there: Any = doc
        for key in to:
            there = there.setdefault(key, {}) if isinstance(there, dict) else None
        if not isinstance(there, dict) or new in there:
            raise ConfigError(f"{x.old} is now {x.new}; the file cannot have both")
        there[new] = at.pop(old)
        out.append(f"{x.old} is now {x.new}; version {x.until} will refuse the old name")
    return tuple(out)


def read(raw: bytes) -> tuple[ConsumerConfig, tuple[str, ...]]:
    """(the configuration in a file, what will have to change in it), or `ConfigError` with every
    problem in it."""
    doc = document(raw)
    old = _rename(doc, RENAMED)
    try:
        return ConsumerConfig.model_validate(doc), old
    except ValidationError as exc:
        raise ConfigError(told(exc)) from None


def parse(raw: bytes) -> ConsumerConfig:
    return read(raw)[0]


def _said(model: Strict) -> dict:
    """What a file says, without the keys it leaves out."""
    return model.model_dump(mode="json", exclude_none=True)


def _beyond(policy: dict, org: ConsumerConfig, own: ConsumerConfig) -> list[str]:
    """What a repository's file would loosen of what its organisation has in force (`policy`)."""
    gate, mine, theirs = policy["gate"], own.gate, org.gate
    out = []
    for key in ("warn_kg_co2e_yr", "ack_kg_co2e_yr"):
        value, limit = getattr(mine, key), getattr(org.limits, key, None)
        limit = getattr(theirs, key) if limit is None else limit
        if value is not None and limit is not None and value > limit:
            out.append(f"gate.{key} is {value:g}, and the organisation allows up to {limit:g}")
    neutral = "neutral"
    if mine.not_evaluated_conclusion == neutral != gate["not_evaluated_conclusion"]:
        out.append("gate.not_evaluated_conclusion: only the organisation can make it neutral")
    for key in ("min_coverage", "assumed_gpu_utilisation"):
        value = getattr(mine, key)
        if value is not None and value < gate.get(key, 0.0):
            out.append(f"gate.{key} is {value:g}, below the {gate[key]:g} in force")
    for key in ("assumed_utilisation_band", "ack_label"):
        value = getattr(mine, key)
        if getattr(theirs, key) is not None and value not in (None, gate[key]):
            out.append(f"gate.{key} is set by the organisation")
    if mine.break_glass is not None:
        out.append("gate.break_glass belongs to the organisation")
    taken = {r["name"] for r in gate.get("rules", ())}
    out += [f"gate.rules: {r.name!r} exists already" for r in mine.rules or () if r.name in taken]
    if org.schedule_allowed_environments is not None:
        known = org.schedule_allowed_environments
        more = [e for e in own.schedule_allowed_environments or () if e not in known]
        out += [f"schedule_allowed_environments: {e!r} is not in the organisation's" for e in more]
    return out


def _approval(old: dict, new: dict) -> dict:
    """Both, where they ask for different things. One key cannot say two teams or two tickets, so
    a file that needs those uses a rule."""
    out = old | new
    if old.get("separation_of_duties"):
        out["separation_of_duties"] = True
    if "min_reason_chars" in old and "min_reason_chars" in new:
        out["min_reason_chars"] = max(old["min_reason_chars"], new["min_reason_chars"])
    return out


def _apply(policy: dict, c: ConsumerConfig) -> None:
    said = _said(c.gate)
    gate = policy.get("gate", {})
    if "approval" in said:
        said["approval"] = _approval(gate.get("approval", {}), said["approval"])
    if "rules" in said:  # one with the name of an earlier rule takes its place
        names = {r["name"] for r in said["rules"]}
        said["rules"] = [r for r in gate.get("rules", []) if r["name"] not in names] + said["rules"]
    policy["gate"] = gate | said
    if c.schedule_allowed_environments is not None:
        policy["schedule_allowed_environments"] = c.schedule_allowed_environments
    tags = policy["required_tags"]
    policy["required_tags"] = tags + [t for t in c.required_tags if t not in tags]
    policy["protected_tags"] = policy["protected_tags"] + [_said(t) for t in c.protected_tags]


def _sweep(base: dict, org: ConsumerConfig | None, own: ConsumerConfig | None) -> dict:
    """The stricter of two files counts, and a conflict is no error: the gate reads these files too,
    and an organisation must be able to stop the sweep without failing its checks (ADR-0068)."""
    out = Sweep.model_validate(base).model_dump(mode="json")
    said = [c.sweep.model_dump(mode="json", exclude_unset=True) for c in (org, own) if c]
    for key in ("max_open", "max_per_week"):
        if given := [s[key] for s in said if key in s]:
            out[key] = min(given)
    out["quiet_hours"] += [q for s in said for q in s.get("quiet_hours", ())]
    stopped = org is not None and _said_no(org.sweep)
    out["pull_requests"] = own is not None and own.sweep.pull_requests and not stopped
    return out


def _said_no(sweep: Sweep) -> bool:
    return "pull_requests" in sweep.model_fields_set and not sweep.pull_requests


def merge(
    policy: dict,
    suppressions: dict,
    org: ConsumerConfig | None,
    own: ConsumerConfig | None,
    default_cpu: float,
) -> tuple[dict, dict]:
    """The policy and suppressions in force: the defaults, changed by the organisation's file, then
    by the repository's, which can only make the organisation's stricter (ADR-0047). Raises
    `ConfigError` when it does not, or when the result does not hold together. `default_cpu` is
    the load the factors assume without telemetry; a range that leaves it out would not contain its
    own figure.
    """
    policy = copy.deepcopy(policy)
    entries = list(suppressions.get("suppressions") or [])
    if own is not None and own.limits is not None:
        raise ConfigError("`limits` belongs in an organisation's configuration")
    if org is not None:
        _apply(policy, org)
        for key in ("warn_kg_co2e_yr", "ack_kg_co2e_yr"):
            limit, value = getattr(org.limits, key, None), policy["gate"][key]
            if limit is not None and limit < value:
                raise ConfigError(
                    f"limits.{key} is below the {value:g} in force; set gate.{key} as well"
                )
    if own is not None:
        if org is not None and (wrong := _beyond(policy, org, own)):
            raise ConfigError("; ".join(wrong[:20]))
        approval, asked = policy["gate"].get("approval", {}), own.gate.approval
        if asked is not None:
            for key in ("approvers", "ticket"):
                if key in approval and getattr(asked, key) is not None:
                    raise ConfigError(
                        f"gate.approval.{key} is set already; ask for more in a rule, with "
                        "`paths: ['.']`"
                    )
        _apply(policy, own)
    if "sweep" in policy or any(c.sweep.model_fields_set for c in (org, own) if c):
        policy["sweep"] = _sweep(policy.get("sweep") or {}, org, own)
    entries += [_said(s) for c in (org, own) if c is not None for s in c.suppressions]
    gate = policy["gate"]
    if gate["warn_kg_co2e_yr"] > gate["ack_kg_co2e_yr"]:
        raise ConfigError(
            f"gate.warn_kg_co2e_yr ({gate['warn_kg_co2e_yr']:g}) is above gate.ack_kg_co2e_yr "
            f"({gate['ack_kg_co2e_yr']:g})"
        )
    low, high = gate["assumed_utilisation_band"]
    for what, load in (("CPU", default_cpu), ("GPU", gate["assumed_gpu_utilisation"])):
        if not low <= load <= high:
            raise ConfigError(
                f"gate.assumed_utilisation_band ({low:g} to {high:g}) must contain the assumed "
                f"{what} load, {load:g}"
            )
    merged = suppressions | {"suppressions": entries}
    Policy.from_docs(policy, merged)
    return policy, merged


def _without_null(node: Any) -> Any:
    """A key that is not given is left out, never null, so the schema does not offer null."""
    if isinstance(node, list):
        return [_without_null(x) for x in node]
    if not isinstance(node, dict):
        return node
    node = {k: _without_null(v) for k, v in node.items() if v is not None}
    options = node.get("anyOf")
    if options and {"type": "null"} in options:
        rest = [o for o in options if o != {"type": "null"}]
        del node["anyOf"]
        node = (rest[0] if len(rest) == 1 else {"anyOf": rest}) | node
    return node


SCHEMAS: dict[str, tuple[type[Strict], str]] = {  # by the name of the file each one is for
    "config": (ConsumerConfig, "EmissionGate configuration"),
    "policy": (PolicyFile, "EmissionGate policy"),
    "suppressions": (SuppressionsFile, "EmissionGate suppressions"),
}


def schema(kind: str = "config") -> str:
    """The JSON Schema shipped as `data/<kind>.schema.json`, for editors and other tools."""
    model, title = SCHEMAS[kind]
    doc = _without_null(model.model_json_schema())
    head = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"{SCHEMA_ROOT}/{kind}.schema.json",
        "title": title,
    }
    return json.dumps(head | {k: v for k, v in doc.items() if k != "title"}, indent=2) + "\n"
