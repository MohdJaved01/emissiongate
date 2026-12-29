"""A copy of a plan without what is in it that nobody else may read (ADR-0073). Pure.

A plan holds passwords and keys in plain text. Some pipelines can hand it to the next job only
through a store that everybody who reads the repository can open. This keeps what the gate reads,
which is a list of attributes of some types of resources, and puts a mark in place of every other
value: also of an `id`, which for a `random_string` is the password. The same value gets the same
mark, so that what changed can still be seen. The marks are made with a key that is new each time
and kept nowhere, so nobody can try out passwords against them outside of this plan.

Names stay as they are: of resources, modules, attributes, and the keys of maps.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable
from typing import Any

from emissiongate.core.planjson import changes, is_region, load
from emissiongate.core.runs import READERS

# The types whose attributes are read: what runs, what those refer to, and disks.
READ = frozenset(READERS) | {
    "aws_autoscaling_schedule",
    "aws_ebs_volume",
    "aws_ecs_task_definition",
    "aws_launch_configuration",
    "aws_launch_template",
    "aws_sagemaker_endpoint_configuration",
}
# What is read of them, and of the blocks in this list. Everything else is marked.
KEPT = frozenset(  # one text, because a list of so many names would be a page long
    """
    arn autoscaling_group_name availability_zone broker_node_group_info capacity_provider
    capacity_provider_strategy cluster_config cluster_type count cpu cpu_architecture
    db_cluster_instance_class dedicated_master_count dedicated_master_enabled
    dedicated_master_type default_version desired_capacity desired_capacity_type desired_count
    desired_size enabled end_time endpoint_config_name id initial_instance_count instance_class
    instance_count instance_requirements instance_type instance_types latest_version
    launch_configuration launch_template launch_template_id launch_template_name
    launch_template_specification launch_type max_capacity max_size memory min_capacity min_size
    mixed_instances_policy multi_az name node_config node_options node_type num_cache_clusters
    num_cache_nodes num_node_groups number_of_broker_nodes number_of_nodes override
    production_variants recurrence region replicas_per_node_group replication_group_id
    requires_compatibilities runtime_platform scaling_config schedule scheduling_strategy
    serverless_config shadow_production_variants size tag tag_specifications tags tags_all
    task_definition time_zone type update_default_version version warm_count warm_enabled
    warm_type weighted_capacity
    """.split()  # noqa: SIM905
)
PLACE = frozenset({"arn", "availability_zone", "region"})  # of any other resource of AWS
TAGS = frozenset({"tag", "tags", "tags_all"})  # the policy asks for any of them
ENTRY = ("address", "module_address", "mode", "type", "name", "index", "provider_name", "deposed")
Mark = Callable[[Any], Any]


def _marker(key: bytes) -> Mark:
    def mark(value: Any) -> Any:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, dict):
            return {k: mark(v) for k, v in value.items()}
        if isinstance(value, list):
            return [mark(v) for v in value]
        said = json.dumps(value).encode()
        return "~" + hmac.new(key, said, hashlib.sha256).hexdigest()[:24]

    return mark


def _kept(tf_type: object) -> frozenset[str]:
    """The attributes of a resource of this type that stay readable."""
    if tf_type in READ:
        return KEPT
    return PLACE if str(tf_type).startswith("aws_") else frozenset()


def _values(value: Any, secret: Any, mark: Mark, kept: frozenset[str], tags: bool = False) -> Any:
    """The attributes of a resource or a block. `secret` is the plan's own note of what is
    sensitive: that gets one mark, whatever its name. Below a name that is not in `kept` nothing is
    kept, because a map of the user's can have any keys."""
    if secret is True:
        return value if value is None else mark(json.dumps(value))
    if isinstance(value, dict):
        known = secret if isinstance(secret, dict) else {}
        return {
            k: _values(v, known.get(k), mark, kept, tags or k in TAGS)
            if tags or k in kept
            else _values(v, known.get(k), mark, frozenset())
            for k, v in value.items()
        }
    if isinstance(value, list):
        masks = [*secret] if isinstance(secret, list) else []
        masks += [None] * (len(value) - len(masks))
        return [_values(v, m, mark, kept, tags) for v, m in zip(value, masks, strict=False)]
    return value if kept else mark(value)


def _attributes(value: Any, secret: Any, mark: Mark, kept: frozenset[str]) -> Any:
    return _values(value, secret, mark, kept) if isinstance(value, dict) else mark(value)


def _entry(entry: dict, mark: Mark) -> dict:
    change = entry["change"]
    out: dict[str, Any] = {"actions": change["actions"]}
    for side in ("before", "after"):
        secret = change.get(f"{side}_sensitive")
        out[side] = _attributes(change.get(side), secret, mark, _kept(entry.get("type")))
        out[f"{side}_sensitive"] = secret
    out["after_unknown"] = change.get("after_unknown")
    return {k: entry[k] for k in ENTRY if k in entry} | {"change": out}


def _expression(value: Any, mark: Mark, kept: frozenset[str] = frozenset()) -> Any:
    """What is written for one argument: references are names, constants are values."""
    if isinstance(value, list):  # blocks
        return [_block(v, mark, kept) for v in value]
    if not isinstance(value, dict):
        return mark(value)
    names = value.get("references")
    if isinstance(names, list) and all(isinstance(n, str) for n in names):
        return {"references": names}
    if set(value) == {"constant_value"}:
        return {"constant_value": _values(value["constant_value"], None, mark, kept)}
    return _block(value, mark, kept)


def _block(value: Any, mark: Mark, kept: frozenset[str] = frozenset()) -> Any:
    """The arguments of a resource, a block or a call, by name."""
    if not isinstance(value, dict):
        return mark(value)
    return {k: _expression(v, mark, kept if k in kept else frozenset()) for k, v in value.items()}


def _module(module: Any, mark: Mark) -> Any:
    if not isinstance(module, dict):
        return module
    out: dict[str, Any] = {"resources": [], "module_calls": {}, "outputs": {}}
    for r in module.get("resources") or []:
        kept = {k: r[k] for k in (*ENTRY, "provider_config_key") if k in r}
        if "expressions" in r:
            kept["expressions"] = _block(r["expressions"], mark, _kept(r.get("type")))
        for name in ("for_each_expression", "count_expression"):
            if name in r:
                kept[name] = _expression(r[name], mark)
        out["resources"].append(kept)
    for name, call in (module.get("module_calls") or {}).items():
        source = call.get("source")
        ours = isinstance(source, str) and source.startswith(("./", "../"))
        kept = {"source": source if ours else mark(source)}  # another can hold a password
        if "expressions" in call:
            kept["expressions"] = _block(call["expressions"], mark)
        for part in ("for_each_expression", "count_expression"):
            if part in call:
                kept[part] = _expression(call[part], mark)
        kept["module"] = _module(call.get("module") or {}, mark)
        out["module_calls"][name] = kept
    for name, output in (module.get("outputs") or {}).items():
        if isinstance(output, dict) and "expression" in output:
            out["outputs"][name] = {"expression": _expression(output["expression"], mark)}
    return out


def strip(raw: bytes, key: bytes) -> dict:
    """The plan in `raw`, with marks. `PlanError` if the gate would not read it either."""
    doc = load(raw)
    changes(doc)  # nothing below meets a shape that this has not seen
    mark = _marker(key)
    config = doc.get("configuration") or {}
    providers = {}
    for name, p in (config.get("provider_config") or {}).items():
        given = p.get("expressions") if isinstance(p, dict) else None
        providers[name] = {k: p[k] for k in ("name", "alias", "module_address") if k in p} | (
            {"expressions": _block(given, mark, frozenset({"region"}))}
            if isinstance(given, dict)
            else {}
        )
    said = {
        name: {"value": v["value"] if is_region(v["value"]) else mark(v["value"])}
        for name, v in (doc.get("variables") or {}).items()
        if isinstance(v, dict) and "value" in v
    }
    drift = [
        {k: e[k] for k in ENTRY if k in e} | {"change": {"actions": e["change"]["actions"]}}
        for e in doc.get("resource_drift") or []
        if e["mode"] == "managed" and not e.get("deposed")
    ]
    return {
        "format_version": doc["format_version"],
        "terraform_version": doc["terraform_version"],
        "variables": said,
        "resource_changes": [
            _entry(e, mark)
            for e in doc.get("resource_changes") or []
            if e["mode"] == "managed" and not e.get("deposed")
        ],
        "resource_drift": drift,
        "configuration": {
            "provider_config": providers,
            "root_module": _module(config.get("root_module") or {}, mark),
        },
    }
