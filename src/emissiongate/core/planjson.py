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

MAX_BYTES = 256 * 1024 * 1024
MAX_LOOKED_AT = 3_000_000  # resources that references lead to: some seconds (ADR-0062)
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
    unknown: dict = field(default_factory=dict, repr=False)  # the plan's `after_unknown`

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

    # A large plan asks these for every resource, so each is worked out once (ADR-0062).

    @cached_property
    def _types(self) -> dict[str, list[Instance]]:
        out: dict[str, list[Instance]] = {}
        for i in self.instances:
            out.setdefault(i.type, []).append(i)
        return out

    @cached_property
    def _names(self) -> dict[tuple[str, str], dict[str, dict[Key, Instance]]]:
        """Instances by key, by name, by (type, module)."""
        out: dict[tuple[str, str], dict[str, dict[Key, Instance]]] = {}
        for i in self.instances:
            out.setdefault((i.type, i.module), {}).setdefault(i.name, {})[i.key] = i
        return out

    @cached_property
    def _said(self) -> dict[tuple[str, str], dict[str, list[Instance]]]:
        return {}

    @cached_property
    def _looked_at(self) -> list[int]:
        return [0]

    def looked_at(self, found: int) -> None:
        """Count what references lead to. With an index that a plan does not say, each of many
        resources can mean each of many others."""
        self._looked_at[0] += found
        if self._looked_at[0] > MAX_LOOKED_AT:
            raise PlanError("its resources refer to too many others by an index it does not say")

    @cached_property
    def modules(self) -> dict[tuple[str, str], set[str]]:
        """The addresses of the modules that have a resource, by (their parent, their name)."""
        out: dict[tuple[str, str], set[str]] = {}
        for module in {i.module for i in self.instances if i.module}:
            if steps := list(MODULE_STEP.finditer(module)):
                out.setdefault((_parent(module), steps[-1].group(1)), set()).add(module)
        return out

    @cached_property
    def scheduled(self) -> tuple[dict[str, list[Instance]], set[str]]:
        return _schedules(self)

    def of(self, tf_type: str) -> list[Instance]:
        return self._types.get(tf_type, [])

    def named(self, tf_type: str, module: str) -> dict[str, dict[Key, Instance]]:
        """The resources of a type in a module: by name, then by count or for_each key."""
        return self._names.get((tf_type, module), {})

    def saying(self, tf_type: str, attribute: str, value: Any) -> list[Instance]:
        """The instances of a type with this value, which is not null, in an attribute."""
        if not isinstance(value, str):
            return [t for t in self.of(tf_type) if t.values.get(attribute) == value]
        if (tf_type, attribute) not in self._said:
            found: dict[str, list[Instance]] = {}
            for t in self.of(tf_type):
                if isinstance(said := t.values.get(attribute), str):
                    found.setdefault(said, []).append(t)
            self._said[tf_type, attribute] = found
        return self._said[tf_type, attribute].get(value, [])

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
    if len({i.address for i in found}) != len(found) or (
        len({(i.group, i.key) for i in found}) != len(found)
    ):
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
    unknown: dict[Any, Any] = {}  # by address: `planned_values` just leaves out such a key of a map
    for entry, actions, change in _entries(plan, "resource_changes"):
        unknown[entry.get("address")] = change.get("after_unknown")
        if actions in FORGET_AND_CREATE:
            address = entry.get("address")
            found = [replace(i, problem=LEFT_RUNNING) if i.address == address else i for i in found]
        if actions == FORGET:
            old = change.get("before"), change.get("before_sensitive")
            found.append(_instance(entry, entry.get("module_address"), *old))
    found = [
        replace(i, unknown=u) if isinstance(u := unknown.get(i.address), dict) else i for i in found
    ]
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
    calls: dict[tuple[str, ...], dict] = field(default_factory=dict, repr=False)  # path -> call
    variables: dict[str, Any] = field(default_factory=dict, repr=False)  # the root module's values
    # Regions of providers that are a variable, for those the code confirms (`locate.regions`).
    regions: dict[str, str] = field(default_factory=dict)

    @classmethod
    def of(cls, plan: dict) -> Config:
        doc = _object(plan.get("configuration") or {}, "the configuration")
        root = _object(doc.get("root_module") or {}, "the configuration's root module")
        resources: dict[tuple[tuple[str, ...], str], dict] = {}
        sources: dict[tuple[str, ...], Any] = {}
        written: dict[tuple[str, ...], dict] = {}
        stack: list[tuple[tuple[str, ...], dict]] = [((), root)]
        while stack:
            path, module = stack.pop()
            for r in _objects(module.get("resources"), "the configuration's resources"):
                # a data source may have the type and name of a resource beside it
                data = "data." if r.get("mode") == "data" else ""
                resources[path, f"{data}{r.get('type')}.{r.get('name')}"] = r
            calls = _object(module.get("module_calls") or {}, "module_calls")
            for name, call in calls.items():
                sources[(*path, name)] = _object(call, "a module call").get("source")
                written[(*path, name)] = call
                inner = call.get("module") or {}
                stack.append(((*path, name), _object(inner, "a module")))
        providers = _object(doc.get("provider_config") or {}, "provider_config")
        given = _object(plan.get("variables") or {}, "variables")
        values = {k: v.get("value") for k, v in given.items() if isinstance(v, dict)}
        return cls(resources, providers, sources, written, values)

    @cached_property
    def _looked_up(self) -> set[tuple[tuple[str, ...] | None, str]]:
        """(module, type) of every data source."""
        found = ((path, name.split(".")) for path, name in self.resources)
        return {(path, name[1]) for path, name in found if name[0] == "data"}

    @cached_property
    def default_tags(self) -> bool:
        """Whether a provider gives tags of its own to what it makes, or may do so."""
        for p in self.providers.values():
            written = p.get("expressions", {}) if isinstance(p, dict) else None
            if not isinstance(written, dict) or "default_tags" in written:
                return True
        return False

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

    def arguments(self, module: str) -> dict:
        """What a module is called with: expressions written in its parent."""
        path = self._path(module)
        expressions = self.calls.get(path, {}).get("expressions") if path else None
        return expressions if isinstance(expressions, dict) else {}

    def call(self, module: str) -> Any:
        """What the call of a module goes over: its `for_each`."""
        path = self._path(module)
        return self.calls.get(path, {}).get("for_each_expression") if path else None

    def output(self, module: str, name: str) -> Any:
        """The expression of one of a module's outputs, written in the module itself."""
        path = self._path(module)
        inner = self.calls.get(path, {}).get("module") if path else None
        outputs = inner.get("outputs") if isinstance(inner, dict) else None
        found = outputs.get(name) if isinstance(outputs, dict) else None
        return found.get("expression") if isinstance(found, dict) else None

    def reads(self, module: str, tf_type: str) -> bool:
        """Whether a module looks up an existing resource of this type (a data source)."""
        return (self._path(module), tf_type) in self._looked_up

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


def is_region(value: Any) -> bool:
    return isinstance(value, str) and REGION.fullmatch(value) is not None


def _own_region(i: Instance) -> str | None:
    """The region an instance states itself: its attribute (AWS provider 6) or its ARN."""
    own, arn = i.values.get("region"), i.values.get("arn")
    if is_region(own):
        return own
    found = ARN.match(arn) if isinstance(arn, str) else None
    return found.group(1) if found and is_region(found.group(1)) else None


def _zone_region(i: Instance) -> str | None:
    zone = i.values.get("availability_zone")
    found = ZONE.fullmatch(zone) if isinstance(zone, str) else None
    return found.group(1) if found else None


def region(i: Instance, side: Side) -> str | None:
    """Where an instance runs, from the strongest source that says so; None when none does.

    In order: the instance itself; its provider's region when that is a constant; the one region the
    provider's other resources are in; its zone, when nothing is written about the provider's
    region. A plan shows `var.x` and a condition on it in the same way, so a variable counts only
    where the code says that the region is that variable and nothing else.
    """
    own = _own_region(i)
    key = side.config.provider_key(i) if side.config else None
    if own or side.config is None or key is None:
        return own or _zone_region(i)
    expression = side.config.provider_region(key)
    constant = expression.get("constant_value") if isinstance(expression, dict) else None
    if constant is not None:
        return constant if is_region(constant) else None
    if key in side.config.regions:
        return side.config.regions[key]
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
    made = side.named(tf_type, i.module)
    if len({m.group(1) for m in found}) > 1:  # `a ? x.one.id : x.two.id`, of which one is not made
        found = [m for m in found if m.group(1) in made]
    if len({m.group(1) for m in found}) != 1:
        return []
    name = found[0].group(1)
    keys = {json.loads(m.group(2)) for m in found if m.group(2)}
    group = made.get(name, {})
    if len(group) > 1:
        own = side.named(i.type, i.module).get(i.name, {})
        others = {n for n in names if not pattern.match(n)}
        if not keys and others == {"each.key"} and group.keys() == own.keys():
            keys = {i.key}
        exact = [group[k] for k in keys if k in group]
        if len(exact) == 1:
            return exact
    side.looked_at(len(group))
    return list(group.values())


STEP = re.compile(
    r"(?:var|local)\.([^.\[\]\"]+)|(module)\.([^.\[\]\"]+)(?:\[[^\]]*\])?\.([^.\[\]\"]+)"
)


def _parent(module: str) -> str:
    """The address of the module that calls this one."""
    last = 0
    for step in MODULE_STEP.finditer(module):
        last = step.start()
    return module[:last].rstrip(".")


# What the argument that gives a module one of these is called, if it is named after it.
CALLED = {
    "aws_launch_template": "template",
    "aws_launch_configuration": "launch_config",
    "aws_ecs_task_definition": "task_def",
    "aws_sagemaker_endpoint_configuration": "endpoint_config",
}
# References that a plan always knows the value of: they lead to no resource.
EACH = re.compile(r"each\.value(?:[.\[].*)?")
KNOWN = re.compile(r"(?:each\.key|count\.index|(?:path|terraform)\..+)")


def _children(module: str, name: str, side: Side) -> set[str]:
    """The addresses of a module called in `module`: one for each of its keys, or the one without a
    key for a module that makes nothing."""
    here = f"{module}." if module else ""
    return side.modules.get((module, name)) or {f"{here}module.{name}"}


def _led_to(i: Instance, names: list[str], tf_type: str, side: Side) -> list[Instance] | None:
    """The instances of `tf_type` that references written in `i` can lead to, through the variables
    of its module and the outputs of the modules that calls. None when something else may be meant:
    a data source, another kind of resource, or anything that cannot be followed.

    A plan does not show what a local is, nor the inside of a `dynamic` block. Then it can be any
    instance the module makes, or is given in an argument that names a template or refers to one.

    `each.value.id` is one part of what `for_each` goes over. A plan lists all references in that
    object together, so those that do not lead to a `tf_type` belong to its other parts.
    """
    config = side.config
    assert config is not None
    found: dict[str, Instance] = {}
    todo: list[tuple[str, tuple[str, ...], bool]] = []  # module, references, part of an object
    seen = set()

    def follow(module: str, refs: list[str], over: Any, part: bool = False) -> None:
        """`over` is the `for_each` that `each` stands for in these references."""
        goes_over = _references(over)
        if goes_over and any(EACH.fullmatch(r) for r in refs):
            refs = [r for r in refs if not EACH.fullmatch(r)]
            for ref in goes_over:
                step = STEP.match(ref)
                if step and ref.startswith("var."):
                    given = _references(config.arguments(module).get(step.group(1)))
                    if given:
                        follow(_parent(module), given, config.call(module), True)
                else:
                    todo.append((module, (ref,), part))
            if not refs:
                return
        todo.append((module, tuple(refs), part))

    follow(i.module, names, config.resource(i).get("for_each_expression"))
    while todo:
        here, refs, part = todo.pop()
        if (here, refs, part) in seen:
            continue
        seen.add((here, refs, part))
        above = _parent(here), config.call(here)
        if any(r.startswith(f"data.{tf_type}.") for r in refs):
            return None
        hidden = not refs or any(r.startswith("local.") for r in refs)
        if hidden and config.reads(here, tf_type):
            return None
        made = [t for keys in side.named(tf_type, here).values() for t in keys.values()]
        side.looked_at(len(made))
        wanted = {r.split(".")[1].split("[")[0] for r in refs if r.startswith(f"{tf_type}.")}
        found |= {t.address: t for t in made if hidden or t.name in wanted}
        given = config.arguments(here)
        for ref in refs:
            step = STEP.match(ref)
            if step and ref.startswith("var."):
                inner = _references(given.get(step.group(1)))
                if inner:
                    follow(above[0], inner, above[1], part)
            elif step and step.group(2):
                for m in _children(here, step.group(3), side):
                    output = config.output(m, step.group(4))
                    if output is None:
                        return None
                    if inner := _references(output):
                        todo.append((m, tuple(inner), part))
            elif not (
                part
                or ref.startswith(("local.", f"{tf_type}."))
                or KNOWN.fullmatch(ref)
                # `module.a.id` is listed as `module.a` too
                or any(r != ref and r.startswith((f"{ref}.", f"{ref}[")) for r in refs)
            ):
                return None
        if hidden:
            for name, expression in given.items():
                inner = _references(expression)
                if CALLED[tf_type] not in name:
                    inner = [r for r in inner if r.startswith(f"{tf_type}.")]
                if inner:
                    follow(above[0], inner, above[1], part)
    return [found[a] for a in sorted(found)]


def is_null(i: Instance, name: str, side: Side) -> bool:
    """Whether an argument that has no value in the plan was given none. The provider then sets it
    after apply, and a plan leaves it out just like a value that is not known yet. The two differ in
    where the value comes from: one that only variables lead to is known."""
    if side.config is None or side.config.expression(i, name) is None:
        return True
    todo, seen = [(i.module, tuple(_references(side.config.expression(i, name))))], set()
    while todo:
        here, refs = todo.pop()
        if (here, refs) in seen:
            continue
        seen.add((here, refs))
        for ref in refs:
            step = STEP.match(ref)
            if step and ref.startswith("var."):
                given = _references(side.config.arguments(here).get(step.group(1)))
                todo.append((_parent(here), tuple(given)))
            elif not KNOWN.fullmatch(ref):
                return False
    return True


def nested(value: Any) -> dict:
    """The first of a list of nested blocks, or {}."""
    return value[0] if isinstance(value, list) and value and isinstance(value[0], dict) else {}


FIRST = "first version"
POLICY = ("mixed_instances_policy", "launch_template", "launch_template_specification")


def _made(i: Instance, side: Side, tf_type: str, expression: Any) -> list[Instance]:
    """The instances of `tf_type` that `i` can mean by a value only known after apply, so one that
    this plan makes: in the module of `i`, or where its reference leads."""
    if side.config is None:
        return []
    return _referenced(i, expression, tf_type, side) or (
        _led_to(i, _references(expression), tf_type, side) or []
    )


def _named(i: Instance, side: Side, argument: str, tf_type: str) -> list[Instance]:
    """The instances of `tf_type` that an argument of `i` names, by name, id or ARN."""
    value = i.values.get(argument)
    if isinstance(value, str) and value:
        found = [t for k in ("name", "id", "arn") for t in side.saying(tf_type, k, value)]
        return sorted({t.address: t for t in found}.values(), key=lambda t: t.address)
    if argument in i.values or side.config is None:  # null or sensitive
        return []
    return _made(i, side, tf_type, side.config.expression(i, argument))


def _only(found: list[Instance], *attributes: str) -> Instance | None:
    """One instance for several that say the same, else None."""
    said = {json.dumps([t.values.get(a) for a in attributes], sort_keys=True) for t in found}
    return found[0] if len(said) == 1 else None


def launch_configuration(i: Instance, side: Side) -> Instance | None:
    found = _named(i, side, "launch_configuration", "aws_launch_configuration")
    return _only(found, "instance_type")


def task_definition(i: Instance, side: Side) -> Instance | None:
    found = _named(i, side, "task_definition", "aws_ecs_task_definition")
    return _only(found, "cpu", "memory", "runtime_platform", "requires_compatibilities")


def endpoint_configuration(i: Instance, side: Side) -> Instance | None:
    found = _named(i, side, "endpoint_config_name", "aws_sagemaker_endpoint_configuration")
    return _only(found, "production_variants", "shadow_production_variants")


def launch_template(i: Instance, side: Side) -> tuple[Instance | None, str | None]:
    """(the launch template a group, a server or a node group runs, None), or (None, what is not
    known).

    (template, FIRST) says that it gets this template's first version, and would not get a second
    one: true of a new group, but it hides a change to an existing one.
    """
    found, block = _templates_named(i, side)
    if len({str(t.values.get("instance_type")) for t in found}) != 1:
        return None, "instance_type"
    versions = {_version(block, t.values) for t in found}
    if versions == {"newest"}:
        return found[0], None
    return (found[0], FIRST) if versions == {FIRST} else (None, "launch template version")


def templates_of(group: Instance, side: Side) -> list[Instance] | None:
    """The launch templates an Auto Scaling group starts from, whatever their type and version;
    None if one is not known. Their tags protect the group also where its policy lists the types."""
    # A group has exactly one of the three. The plan of a new one leaves out a policy it has not.
    if not any(group.values.get(key) for key in POLICY[:2]):
        other = "launch_configuration"  # it has no tags
        written = side.config.expression(group, other) if side.config else None
        return [] if group.values.get(other) or written else None
    overrides = nested(nested(group.values.get(POLICY[0])).get(POLICY[1])).get("override") or []
    if not isinstance(overrides, list) or any(
        not isinstance(o, dict) or o.get(POLICY[2]) for o in overrides
    ):
        return None  # a type may have a launch template of its own
    return _templates_named(group, side)[0] or None


def _templates_named(i: Instance, side: Side) -> tuple[list[Instance], dict]:
    """(the launch templates that `i` may name, its block that names them)."""
    path = POLICY if i.values.get(POLICY[0]) else POLICY[1:2]
    keys = ("launch_template_id", "launch_template_name") if path is POLICY else ("id", "name")
    block: dict = i.values
    written: Any = side.config.expression(i, path[0]) if side.config else None
    for step in path:
        block = nested(block.get(step))
    for step in path[1:]:
        written = nested(written).get(step)
    known = next(
        ((k, name) for k, name in zip(keys, ("id", "name"), strict=True) if block.get(k)), None
    )
    if known:
        found = side.saying("aws_launch_template", known[1], block[known[0]])
    else:
        source = nested(written)
        named = [source.get(k) for k in keys] if source else written
        found = _referenced(i, named, "aws_launch_template", side) if side.config else []
        if not found and i.values.get(path[0]) and not set(keys) & set(block):  # it is being made
            found = _made(i, side, "aws_launch_template", named)
    return found, block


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


def _schedules(side: Side) -> tuple[dict[str, list[Instance]], set[str]]:
    """Scheduled actions per Auto Scaling group address, and the groups where that is not known."""
    groups = side.of("aws_autoscaling_group")
    known: dict[str, list[Instance]] = {}
    unclear: set[str] = set()
    for s in side.of("aws_autoscaling_schedule"):
        name = s.values.get("autoscaling_group_name")
        named = isinstance(name, str) and name
        found = side.saying("aws_autoscaling_group", "name", name) if named else []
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
