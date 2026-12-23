"""Reads plan files: the output of `tofu show -json` or `terraform show -json` (ADR-0031). Pure.

A plan comes from one of two places: the gate's own offline plan of a pull request, or the
customer's plan job, which plans against real state. Both have the same shape. `changes()` reads one
plan made against real state, with each resource before and after. `planned()` reads the state one
plan ends in, so two plans can be compared.

Two rules hold throughout. What a plan does not say is unknown (`None`), never a default. And a plan
holds secrets in plain text, so no message here ever carries anything from inside one, and no `repr`
shows an attribute.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

MAX_BYTES = 64 * 1024 * 1024
FORMAT = re.compile(r"1\.[0-9]{1,4}")
TOOL_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z.+-]{0,30}")
MODULE_STEP = re.compile(r'module\.([^.\[\]"]+)(?:\[(?:[0-9]+|"(?:[^"\\]|\\.)*")\])?(?:\.|\Z)')
REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]")
ZONE = re.compile(r"([a-z]{2}(?:-[a-z]+)+-[0-9])[a-z]")
ARN = re.compile(r"arn:aws[a-z-]*:[a-z0-9-]+:([a-z0-9-]*):")
SHOW = "save the output of `tofu show -json PLAN` (or `terraform show -json PLAN`)"

AFTER_ONLY = {("create",)}
BEFORE_ONLY = {("delete",)}
BOTH = {("no-op",), ("update",), ("delete", "create"), ("create", "delete")}
FORGET = ("forget",)  # leaves the state but keeps running
FORGET_AND_CREATE = {("forget", "create"), ("create", "forget")}
LEFT_RUNNING = "the resource it replaces, left running"
Key = str | int | None


class PlanError(ValueError):
    """A plan this reader refuses. The message is safe to publish."""


@dataclass(frozen=True)
class Instance:
    """One resource instance on one side of a comparison."""

    address: str
    module: str  # "" in the root module, else its address: `module.app["eu"].module.web`
    type: str
    name: str
    key: Key  # count index or for_each key
    values: dict = field(repr=False)  # attributes; unknown ones are absent, sensitive ones are None
    raw: dict = field(repr=False)  # as written, only ever compared
    problem: str | None = None

    @property
    def group(self) -> str:
        """The address without the resource's own count or for_each key."""
        return f"{self.module}.{self.type}.{self.name}" if self.module else self.short

    @property
    def short(self) -> str:
        return f"{self.type}.{self.name}"


@dataclass(frozen=True)
class Side:
    """The instances on one side, and the configuration if it describes this side."""

    instances: tuple[Instance, ...]
    config: Config | None = field(default=None, repr=False)

    def of(self, tf_type: str) -> list[Instance]:
        return [i for i in self.instances if i.type == tf_type]

    @cached_property
    def provider_regions(self) -> dict[str, set[str]]:
        """Regions seen on the resources of each provider configuration."""
        out: dict[str, set[str]] = {}
        for i in self.instances:
            key = self.config.provider_key(i) if self.config else None
            seen = _own_region(i)
            if key and seen:
                out.setdefault(key, set()).add(seen)
        return out


@dataclass(frozen=True)
class Changes:
    before: Side
    after: Side
    drifted: frozenset[str]  # groups changed outside the code since the last apply


# ---- the file ----


def _unique(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise PlanError("it has an object that names the same key twice")
    return out


def _no_constant(_: str) -> None:
    raise PlanError("it is not standard JSON (NaN or Infinity)")


def load(raw: bytes) -> dict:
    """The plan document, or `PlanError` for anything this reader does not know how to read."""
    if len(raw) > MAX_BYTES:
        raise PlanError(f"it is larger than {MAX_BYTES >> 20} MiB")
    if raw[:2] == b"PK":
        raise PlanError(f"it is a binary plan file; {SHOW}")
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise PlanError("it is UTF-16, which `>` writes in Windows PowerShell; write it as UTF-8")
    try:
        doc = json.loads(
            raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_no_constant
        )
    except UnicodeDecodeError:
        raise PlanError("it is not UTF-8 text") from None
    except PlanError:
        raise
    except (ValueError, RecursionError):
        raise PlanError(f"it is not one JSON document; {SHOW}") from None
    if not isinstance(doc, dict):
        raise PlanError("it is not a JSON object")
    version = doc.get("format_version")
    if not isinstance(version, str) or not FORMAT.fullmatch(version):
        raise PlanError("its format_version is not 1.x, the only format this version reads")
    tool = doc.get("terraform_version")
    if not isinstance(tool, str) or not TOOL_VERSION.fullmatch(tool):
        raise PlanError("it does not say which version wrote it (terraform_version)")
    if doc.get("errored"):
        raise PlanError("the plan ended with an error, so it does not list every change")
    if doc.get("complete") is False or doc.get("deferred_changes"):
        raise PlanError("the plan is not complete (-target, or changes deferred to a later plan)")
    return doc


# ---- instances ----


def _object(value: Any, what: str) -> dict:
    if not isinstance(value, dict):
        raise PlanError(f"{what} is not an object")
    return value


def _objects(value: Any, what: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise PlanError(f"{what} is not a list of objects")
    return value


def _visible(value: Any, sensitive: Any) -> Any:
    """`value` with everything marked sensitive replaced by None (known, but not to be used)."""
    if sensitive is True:
        return None
    if isinstance(value, dict) and isinstance(sensitive, dict):
        return {k: _visible(v, sensitive.get(k)) for k, v in value.items()}
    if isinstance(value, list) and isinstance(sensitive, list):
        masks = [*sensitive, *([None] * len(value))]
        return [_visible(v, m) for v, m in zip(value, masks, strict=False)]
    return value


def _instance(entry: dict, module: Any, values: Any, sensitive: Any, problem=None) -> Instance:
    address, tf_type, name = (entry.get(k) for k in ("address", "type", "name"))
    if not all(isinstance(x, str) and x for x in (address, tf_type, name)):
        raise PlanError("a resource has no address, type or name")
    key = entry.get("index")
    if isinstance(key, bool) or not isinstance(key, str | int | None):
        raise PlanError("a resource has an index that is neither a number nor text")
    raw = _object(values, "the values of a resource")
    visible = _visible(raw, sensitive)
    out = Instance(
        address, module or "", tf_type, name, key, visible if visible else {}, raw, problem
    )
    if address != out.group and not (key is not None and address.startswith(out.group + "[")):
        raise PlanError("a resource's address does not match its module, type and name")
    return out


def _managed(entry: dict) -> bool:
    mode = entry.get("mode")
    if not isinstance(mode, str):
        raise PlanError("a resource has no mode")
    return mode == "managed"  # data sources and ephemeral resources are not infrastructure


def _side(found: list[Instance], config: Config | None) -> Side:
    if len({i.address for i in found}) != len(found):
        raise PlanError("it lists the same resource twice")
    return Side(tuple(sorted(found, key=lambda i: i.address)), config)


def _change(entry: dict) -> tuple[tuple[str, ...], dict]:
    change = _object(entry.get("change"), "a resource's change")
    actions = change.get("actions")
    if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
        raise PlanError("a resource's change has no actions")
    return tuple(actions), change


def _entries(plan: dict, key: str) -> Iterator[tuple[dict, tuple[str, ...], dict]]:
    """Managed resources in `resource_changes` or `resource_drift`, without deposed objects: those
    are left over from an interrupted replacement and belong to no configured resource."""
    for entry in _objects(plan.get(key), key):
        if _managed(entry) and not entry.get("deposed"):
            yield entry, *_change(entry)


def changes(plan: dict) -> Changes:
    """Both sides of one plan made against real state, from `resource_changes`."""
    if plan.get("resource_changes") is None and (
        not isinstance(plan.get("planned_values"), dict) or _planned_values(plan)
    ):
        raise PlanError("it has no resource_changes; is it a plan, and not a state?")
    before: list[Instance] = []
    after: list[Instance] = []
    for entry, actions, change in _entries(plan, "resource_changes"):
        module = entry.get("module_address")
        old = change.get("before"), change.get("before_sensitive")
        new = change.get("after"), change.get("after_sensitive")
        if actions in BOTH:
            before.append(_instance(entry, module, *old))
            after.append(_instance(entry, module, *new))
        elif actions in AFTER_ONLY:
            after.append(_instance(entry, module, *new))
        elif actions in BEFORE_ONLY:
            before.append(_instance(entry, module, *old))
        elif actions == FORGET:
            kept = _instance(entry, module, *old)
            before.append(kept)
            after.append(kept)
        elif actions in FORGET_AND_CREATE:
            before.append(_instance(entry, module, *old))
            after.append(_instance(entry, module, *new, LEFT_RUNNING))
        else:
            raise PlanError("it has a change with an action this version does not know")
    drifted = frozenset(
        _instance(entry, entry.get("module_address"), {}, None).group
        for entry, _, _ in _entries(plan, "resource_drift")
    )
    # The configuration is the head's. It says nothing certain about how things were before.
    return Changes(_side(before, None), _side(after, Config.of(plan)), drifted)


def _planned_values(plan: dict) -> list[Instance]:
    values = _object(plan.get("planned_values"), "planned_values")
    modules = [_object(values.get("root_module") or {}, "the root module")]
    out = []
    while modules:
        module = modules.pop()
        for r in _objects(module.get("resources"), "a module's resources"):
            if _managed(r):
                sensitive = r.get("sensitive_values")
                out.append(_instance(r, module.get("address"), r.get("values") or {}, sensitive))
        modules.extend(_objects(module.get("child_modules"), "child_modules"))
    return out


def planned(plan: dict) -> Side:
    """The state a plan ends in. A resource it only forgets keeps running, so it is still there."""
    found = _planned_values(plan)
    for entry, actions, change in _entries(plan, "resource_changes"):
        if actions in FORGET_AND_CREATE:
            address = entry.get("address")
            found = [replace(i, problem=LEFT_RUNNING) if i.address == address else i for i in found]
        if actions == FORGET:
            old = change.get("before"), change.get("before_sensitive")
            found.append(_instance(entry, entry.get("module_address"), *old))
    return _side(found, Config.of(plan))


# ---- the configuration: references and provider settings ----


def _references(expression: Any) -> list[str]:
    """Every reference in an expression, or in a list of nested blocks."""
    out: list[str] = []
    stack = [expression]
    while stack:
        e = stack.pop()
        if isinstance(e, list):
            stack.extend(e)
        elif isinstance(e, dict):
            names = e.get("references")
            if isinstance(names, list):
                out.extend(n for n in names if isinstance(n, str))
            else:
                stack.extend(e.values())
    return out


@dataclass(frozen=True)
class Config:
    resources: dict[tuple[tuple[str, ...], str], dict] = field(repr=False)
    providers: dict = field(repr=False)
    modules: dict[tuple[str, ...], Any] = field(default_factory=dict, repr=False)  # path -> source

    @classmethod
    def of(cls, plan: dict) -> Config:
        doc = _object(plan.get("configuration") or {}, "the configuration")
        root = _object(doc.get("root_module") or {}, "the configuration's root module")
        resources: dict[tuple[tuple[str, ...], str], dict] = {}
        sources: dict[tuple[str, ...], Any] = {}
        stack: list[tuple[tuple[str, ...], dict]] = [((), root)]
        while stack:
            path, module = stack.pop()
            for r in _objects(module.get("resources"), "the configuration's resources"):
                resources[path, f"{r.get('type')}.{r.get('name')}"] = r
            calls = _object(module.get("module_calls") or {}, "module_calls")
            for name, call in calls.items():
                sources[(*path, name)] = _object(call, "a module call").get("source")
                inner = call.get("module") or {}
                stack.append(((*path, name), _object(inner, "a module")))
        providers = _object(doc.get("provider_config") or {}, "provider_config")
        return cls(resources, providers, sources)

    @staticmethod
    def _path(module: str) -> tuple[str, ...] | None:
        """The names in a module's address, without its keys."""
        path, pos = [], 0
        while pos < len(module):
            step = MODULE_STEP.match(module, pos)
            if step is None:
                return None
            path.append(step.group(1))
            pos = step.end()
        return tuple(path)

    def resource(self, i: Instance) -> dict:
        path = self._path(i.module)
        return {} if path is None else self.resources.get((path, i.short), {})

    def declares(self, path: tuple[str, ...]) -> set[str]:
        """The managed resources and the module calls written in one module."""
        own = {
            n for (p, n), r in self.resources.items() if p == path and r.get("mode") == "managed"
        }
        return own | {f"module.{p[-1]}" for p in self.modules if p[:-1] == path}

    def directory(self, module: str, root: str) -> str | None:
        """Where a module's files are, from the local paths it is called with; None for a module
        that comes from elsewhere, or lies outside the repository."""
        path = self._path(module)
        folder = root
        for n in range(1, len(path or ()) + 1):
            source = self.modules.get(path[:n]) if path else None
            if not isinstance(source, str) or not source.startswith(("./", "../")):
                return None
            folder = posixpath.normpath(posixpath.join(folder, source)).removeprefix("./")
            folder = "" if folder == "." else folder
            if folder.startswith(".."):
                return None
        return None if path is None else folder

    def omits(self, i: Instance, name: str) -> bool:
        """Whether the configuration of `i` is here and does not set `name`."""
        expressions = self.resource(i).get("expressions")
        return isinstance(expressions, dict) and name not in expressions

    def expression(self, i: Instance, name: str) -> Any:
        expressions = self.resource(i).get("expressions")
        return expressions.get(name) if isinstance(expressions, dict) else None

    def provider_key(self, i: Instance) -> str | None:
        key = self.resource(i).get("provider_config_key")
        return key if isinstance(key, str) else None

    def provider_region(self, key: str) -> Any:
        """The provider's `region` expression, or None."""
        provider = self.providers.get(key)
        expressions = provider.get("expressions") if isinstance(provider, dict) else None
        return expressions.get("region") if isinstance(expressions, dict) else None


# ---- questions about an instance ----


def _is_region(value: Any) -> bool:
    return isinstance(value, str) and REGION.fullmatch(value) is not None


def _own_region(i: Instance) -> str | None:
    """The region an instance states itself: its attribute (AWS provider 6) or its ARN."""
    own, arn = i.values.get("region"), i.values.get("arn")
    if _is_region(own):
        return own
    found = ARN.match(arn) if isinstance(arn, str) else None
    return found.group(1) if found and _is_region(found.group(1)) else None


def _zone_region(i: Instance) -> str | None:
    zone = i.values.get("availability_zone")
    found = ZONE.fullmatch(zone) if isinstance(zone, str) else None
    return found.group(1) if found else None


def region(i: Instance, side: Side) -> str | None:
    """Where an instance runs, from the strongest source that says so; None when none does.

    In order: the instance itself; its provider's region when that is a constant; the one region the
    provider's other resources are in; its zone, when nothing is written about the provider's
    region. A variable is no source: a plan shows `var.x` and a condition on it in the same way.
    """
    own = _own_region(i)
    key = side.config.provider_key(i) if side.config else None
    if own or side.config is None or key is None:
        return own or _zone_region(i)
    expression = side.config.provider_region(key)
    constant = expression.get("constant_value") if isinstance(expression, dict) else None
    if constant is not None:
        return constant if _is_region(constant) else None
    names = _references(expression)
    if any(n.startswith("each.") for n in names):  # one provider block, several regions
        return None
    seen = side.provider_regions.get(key, set())
    if seen:
        return next(iter(seen)) if len(seen) == 1 else None
    return None if names else _zone_region(i)


def _referenced(i: Instance, expression: Any, tf_type: str, side: Side) -> list[Instance]:
    """The instances of `tf_type` that `expression`, written in the module of `i`, can mean.

    One of several is picked by a literal key, or by `i`'s own key if the expression says `each.key`
    and nothing else, and both resources have the same keys. Any other index could be any of them:
    a plan shows neither arithmetic on `count.index` nor text built from `each.key`.
    """
    pattern = re.compile(re.escape(tf_type) + r'\.([^.\[\]"]+)(?:\[([0-9]+|"[^"\\]*")\])?(?:\.|\Z)')
    names = _references(expression)
    found = [m for n in names if (m := pattern.match(n))]
    if len({m.group(1) for m in found}) != 1:
        return []
    name = found[0].group(1)
    keys = {json.loads(m.group(2)) for m in found if m.group(2)}
    group = [t for t in side.of(tf_type) if (t.module, t.name) == (i.module, name)]
    if len(group) == 1:
        return group
    alike = {t.key for t in group} == {s.key for s in side.of(i.type) if s.group == i.group}
    if not keys and alike and {n for n in names if not pattern.match(n)} == {"each.key"}:
        keys = {i.key}
    exact = [t for t in group if t.key in keys]
    return exact if len(exact) == 1 else group


def _first(value: Any) -> dict:
    return value[0] if isinstance(value, list) and value and isinstance(value[0], dict) else {}


FIRST = "first version"


def launch_template(asg: Instance, side: Side) -> tuple[Instance | None, str | None]:
    """(the launch template an Auto Scaling group runs, None), or (None, what is not known).

    (template, FIRST) says that the group gets this template's first version, and would not get a
    second one: true of a new group, but it hides a change to an existing one.
    """
    if asg.values.get("mixed_instances_policy"):
        return None, "mixed instances policy"
    if asg.values.get("launch_configuration"):
        return None, "launch configuration"
    block = _first(asg.values.get("launch_template"))
    templates = side.of("aws_launch_template")
    known = next((k for k in ("id", "name") if isinstance(block.get(k), str) and block[k]), None)
    if known:
        found = [t for t in templates if t.values.get(known) == block[known]]
    elif side.config:
        written = side.config.expression(asg, "launch_template")
        source = _first(written)
        named = [source.get("id"), source.get("name")] if source else written
        found = _referenced(asg, named, "aws_launch_template", side)
    else:
        found = []
    if len({str(t.values.get("instance_type")) for t in found}) != 1:
        return None, "instance_type"
    versions = {_version(block, t.values) for t in found}
    if versions == {"newest"}:
        return found[0], None
    return (found[0], FIRST) if versions == {FIRST} else (None, "launch template version")


def _version(block: dict, template: dict) -> str | None:
    """Which version of its template a group runs: "newest", the one the plan describes; FIRST, when
    the template is being made and the group is on version 1 or the default; None for another one.

    A version that is only known after apply comes from the version this plan is about to make.
    """
    if "version" not in block or block["version"] == "$Latest":
        return "newest"
    version, newest = block["version"], template.get("latest_version")
    default = template.get("default_version")
    new = newest is None and default is None
    if version in (None, "", "$Default"):
        if template.get("update_default_version") or (default == newest and not new):
            return "newest"
        return FIRST if new else None
    if new:
        return FIRST if str(version) == "1" else None
    return "newest" if newest is not None and str(newest) == str(version) else None


def schedules(side: Side) -> tuple[dict[str, list[Instance]], set[str]]:
    """Scheduled actions per Auto Scaling group address, and the groups where that is not known."""
    groups = side.of("aws_autoscaling_group")
    known: dict[str, list[Instance]] = {}
    unclear: set[str] = set()
    for s in side.of("aws_autoscaling_schedule"):
        name = s.values.get("autoscaling_group_name")
        named = isinstance(name, str) and name
        found = [g for g in groups if g.values.get("name") == name] if named else []
        if not found and side.config:
            written = side.config.expression(s, "autoscaling_group_name")
            found = _referenced(s, written, "aws_autoscaling_group", side)
        if not found:  # any group, or with a name, one whose own name is not known
            found = [g for g in groups if not (named and isinstance(g.values.get("name"), str))]
            unclear.update(g.address for g in found)
        elif len(found) == 1:
            known.setdefault(found[0].address, []).append(s)
        else:
            unclear.update(g.address for g in found)
    return known, unclear
