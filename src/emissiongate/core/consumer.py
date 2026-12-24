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
from dataclasses import replace
from datetime import date
from typing import Annotated, Any, Literal

import yaml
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
from emissiongate.core.policy import Policy, PolicyError
from emissiongate.core.projection import hours_per_year
from emissiongate.core.projects import Project, label

NAMES = ("config.yml", "config.yaml")  # only the first is read; the second is refused by name
MAX_BYTES = 256 * 1024
SCHEMA_ID = "https://raw.githubusercontent.com/MohdJaved01/emissiongate/main/src/emissiongate/data/config.schema.json"


class ConfigError(PolicyError):
    """A configuration this version refuses."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _weekly(times: list[str]) -> list[str]:
    on, off = times
    hours_per_year([(on, "", 1), (off, "", 0)])  # raises unless one weekly on and off time
    return times


Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
KgPerYear = Annotated[float, Field(ge=0, le=1e12, allow_inf_nan=False)]
Name = Annotated[str, Field(min_length=1, max_length=256)]


class Gate(_Strict):
    """The pull-request gate (docs/GATE.md)."""

    warn_kg_co2e_yr: KgPerYear | None = Field(None, description="Net change that adds a warning.")
    ack_kg_co2e_yr: KgPerYear | None = Field(
        None, description="Net change that needs a human's acknowledgement."
    )
    ack_label: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}$")] | None = (
        Field(None, description="The label that, with a review, acknowledges an increase.")
    )
    not_evaluated_conclusion: Literal["failure", "neutral"] | None = Field(
        None,
        description="The check when a change is not evaluated. GitHub counts neutral as passing.",
    )
    assumed_utilisation_band: Annotated[list[Share], Field(min_length=2, max_length=2)] | None = (
        Field(None, description="Lowest and highest load assumed for a resource without telemetry.")
    )
    assumed_gpu_utilisation: Share | None = Field(
        None, description="GPU load assumed for a resource without telemetry."
    )
    max_suggestions: Annotated[int, Field(ge=0, le=20)] | None = None
    assumed_schedule: (
        Annotated[
            list[Annotated[str, Field(max_length=100)]],
            Field(min_length=2, max_length=2),
            AfterValidator(_weekly),
        ]
        | None
    ) = Field(None, description="On and off time, as weekly cron, of a suggested schedule.")


class ProtectedTag(_Strict):
    key: Name
    values: Annotated[list[Name], Field(min_length=1)]
    action: Literal["refuse", "restrict"]
    allow_interventions: list[Intervention] = []
    forbid: list[Literal["expiration", "deletion"]] = []


class Suppression(_Strict):
    resource_id: Name
    intervention: Intervention | Literal["*"]
    label: Literal["eg/false-positive", "eg/needs-context", "eg/wrong-fix"] | None = None
    until: date | None = Field(None, description="Last day it applies; without it, for good.")
    source_pr: Annotated[str, Field(max_length=500)] | None = None
    reason: Annotated[str, Field(max_length=500)] | None = None


def _inside(path: str) -> str:
    """A path as git writes it, from the top of the repository; "" is the top."""
    clean = posixpath.normpath(path)
    if path.startswith("/") or "\\" in path or ":" in path or clean.split("/")[0] == "..":
        raise ValueError("it must be a path inside the repository, with `/`")
    return "" if clean == "." else clean


ProjectPath = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f\x7f]+$")]


class ProjectConfig(_Strict):
    """A directory that is planned on its own."""

    dir: ProjectPath = Field(description="From the top of the repository; `.` is the top.")
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,99}$")] | None = Field(
        None, description="What the comment calls it. Without it: the directory and workspace."
    )
    workspace: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,89}$")] | None = Field(
        None, description="The OpenTofu workspace, for code that uses `terraform.workspace`."
    )
    var_files: list[ProjectPath] = Field(
        [], description="Variable files for `-var-file`, in order, as paths from `dir`."
    )

    def project(self) -> Project:
        folder = _inside(self.dir)
        files = tuple(_inside(posixpath.join(folder, f)) for f in self.var_files)
        for name in files:
            if not name.endswith((".tfvars", ".tfvars.json")):
                raise ValueError(f"{name[:100]} is not a .tfvars or .tfvars.json file")
        found = Project(folder, self.name or "", self.workspace, files)
        return replace(found, name=found.name or label(found))


def _whole_number(value: Any) -> Any:
    if isinstance(value, bool):  # True equals 1 in Python, and `version: yes` is no version
        raise ValueError("it must be the number 1")
    return value


class ConsumerConfig(_Strict):
    """EmissionGate configuration. Every key but `version` is optional."""

    version: Annotated[Literal[1], BeforeValidator(_whole_number)]
    gate: Gate = Gate()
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

    @model_validator(mode="after")
    def _band_in_order(self) -> ConsumerConfig:
        band = self.gate.assumed_utilisation_band
        if band and band[0] >= band[1]:  # an assumed figure is always a range (invariant 14)
            raise ValueError("gate.assumed_utilisation_band: the first load must be the lower one")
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
            f"line {node.start_mark.line + 1}: {node.value[:40]!r} is not a plain number"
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


def parse(raw: bytes) -> ConsumerConfig:
    """The configuration in a file, or `ConfigError` with every problem in it."""
    if len(raw) > MAX_BYTES:
        raise ConfigError(f"it is larger than {MAX_BYTES >> 10} KiB")
    try:
        doc = yaml.load(raw.decode("utf-8"), Loader=_Loader)  # a SafeLoader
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
    try:
        return ConsumerConfig.model_validate(doc)
    except ValidationError as exc:
        found = [
            ".".join(str(p) for p in e["loc"]) + ": " + e["msg"].removeprefix("Value error, ")
            for e in exc.errors()
        ]
        raise ConfigError("; ".join(x.removeprefix(": ") for x in found[:20])) from None


def merge(
    policy: dict, suppressions: dict, configs: list[ConsumerConfig], default_cpu: float
) -> tuple[dict, dict]:
    """The policy and suppressions in force: the defaults, changed by each configuration in turn.
    Raises `ConfigError` when the result does not hold together. `default_cpu` is the load the
    factors assume without telemetry; a range that leaves it out would not contain its own figure.
    """
    policy = copy.deepcopy(policy)
    entries = list(suppressions.get("suppressions") or [])
    for c in configs:
        policy["gate"] = policy.get("gate", {}) | c.gate.model_dump(exclude_none=True)
        if c.schedule_allowed_environments is not None:
            policy["schedule_allowed_environments"] = c.schedule_allowed_environments
        tags = policy["required_tags"]
        policy["required_tags"] = tags + [t for t in c.required_tags if t not in tags]
        policy["protected_tags"] = policy["protected_tags"] + [
            t.model_dump() for t in c.protected_tags
        ]
        entries += [s.model_dump(mode="json") for s in c.suppressions]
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


def schema() -> str:
    """The JSON Schema shipped as `data/config.schema.json`, for editors and other tools."""
    doc = _without_null(ConsumerConfig.model_json_schema())
    head = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "EmissionGate configuration",
    }
    return json.dumps(head | {k: v for k, v in doc.items() if k != "title"}, indent=2) + "\n"
