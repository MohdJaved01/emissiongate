"""Builds plan JSON in the shape `tofu show -json` writes, for tests. All values are synthetic."""

from __future__ import annotations

import json
from typing import Any

AWS = "registry.opentofu.org/hashicorp/aws"
ACCOUNT = "123456789012"  # AWS's documentation account


def parts(address: str) -> tuple[str, str, str, Any]:
    """`module.a["x"].aws_instance.web[0]` -> module address, type, name, key (simple keys only)."""
    key: Any = None
    if address.endswith("]"):
        address, raw = address[:-1].rsplit("[", 1)
        key = json.loads(raw)
    head, _, name = address.rpartition(".")
    module, _, tf_type = head.rpartition(".")
    return module, tf_type, name, key


def arn(service: str, region: str, rest: str) -> str:
    return f"arn:aws:{service}:{region}:{ACCOUNT}:{rest}"


def resource(address: str, values: dict, **extra: Any) -> dict:
    _, tf_type, name, key = parts(address)
    out = {"address": address, "mode": "managed", "type": tf_type, "name": name}
    if key is not None:
        out["index"] = key
    return out | {"provider_name": AWS, "schema_version": 1, "values": values, **extra}


def change(
    address: str, actions: str, before: dict | None, after: dict | None, **extra: Any
) -> dict:
    module, tf_type, name, key = parts(address)
    out: dict[str, Any] = {"address": address, "mode": "managed", "type": tf_type, "name": name}
    if module:
        out["module_address"] = module
    if key is not None:
        out["index"] = key
    body = {"actions": actions.split("/"), "before": before, "after": after, "after_unknown": {}}
    masks = {k: extra.pop(k) for k in ("before_sensitive", "after_sensitive") if k in extra}
    return out | {"provider_name": AWS, "change": body | masks, **extra}


def config(address: str, expressions: dict | None = None, provider: str = "aws") -> dict:
    _, tf_type, name, _ = parts(address)
    return {
        "address": f"{tf_type}.{name}",
        "mode": "managed",
        "type": tf_type,
        "name": name,
        "provider_config_key": provider,
        "expressions": expressions or {},
    }


def refs(*names: str) -> dict:
    return {"references": list(names)}


REGION = {"constant_value": "eu-west-1"}


def plan(
    changes: list[dict] | None = None,
    resources: list[dict] | None = None,
    configs: list[dict] | None = None,
    region: dict | None = REGION,
    **extra: Any,
) -> dict:
    """A plan document. `resources` in a module are placed in `child_modules` by their address."""
    root: dict[str, Any] = {}
    modules: dict[str, list[dict]] = {}
    for r in resources or []:
        module = parts(r["address"])[0]
        if module:
            modules.setdefault(module, []).append(r)
        else:
            root.setdefault("resources", []).append(r)
    if modules:
        root["child_modules"] = [{"address": a, "resources": rs} for a, rs in modules.items()]
    provider: dict[str, Any] = {"name": "aws", "full_name": AWS}
    if region is not None:
        provider["expressions"] = {"region": region}
    doc: dict[str, Any] = {
        "format_version": "1.2",
        "terraform_version": "1.10.6",
        "planned_values": {"root_module": root} if root else {},
        "configuration": {
            "provider_config": {"aws": provider},
            "root_module": {"resources": configs or []},
        },
        "errored": False,
    }
    if changes is not None:
        doc["resource_changes"] = changes
    return doc | extra


def raw(doc: dict) -> bytes:
    return json.dumps(doc).encode()


# --- the one shape most tests use: an Auto Scaling group with its launch template ----

TEMPLATE_CONFIG = config("aws_launch_template.t")
ASG_CONFIG = config(
    "aws_autoscaling_group.web",
    {
        "launch_template": [
            {
                "id": refs("aws_launch_template.t.id", "aws_launch_template.t"),
                "version": refs("aws_launch_template.t.latest_version", "aws_launch_template.t"),
            }
        ]
    },
)


def template(itype: str = "m5.2xlarge", latest: int | None = 3, **extra: Any) -> dict:
    """A launch template as it is in real state; `latest=None`: a new version is being made."""
    out = {
        "id": "lt-0synthetic",
        "name": "web",
        "arn": arn("ec2", "eu-west-1", "launch-template/lt-0synthetic"),
        "instance_type": itype,
        "default_version": 1,
        "update_default_version": None,
    }
    return out | ({} if latest is None else {"latest_version": latest}) | extra


def asg(desired: int | None = 6, version: str | None = "3", **extra: Any) -> dict:
    block = {"id": "lt-0synthetic", "name": "web"}
    if version is not None:
        block["version"] = version
    return {
        "name": "web",
        "arn": arn("autoscaling", "eu-west-1", "autoScalingGroup:x:autoScalingGroupName/web"),
        "desired_capacity": desired,
        "min_size": 0,
        "max_size": 1000,
        "launch_template": [block],
        "mixed_instances_policy": [],
        "launch_configuration": "",
        "tag": [{"key": "Owner", "value": "data", "propagate_at_launch": True}],
    } | extra


def estate(specs: list) -> dict:
    """The plan of the demo's code, as the sweep makes it: for tests without OpenTofu. That the
    real plan reads the same is for `tests/ground_truth`."""
    resources, configs = [], []
    region = {s.resource_id: s.region for s in specs}
    for s in specs:
        name = s.resource_id.replace("-", "_")
        at, tags = {"region": region[s.resource_id]}, {"tags": s.tags, "tags_all": s.tags}
        if s.kind == "ec2_asg":
            group, lt = f"aws_autoscaling_group.{name}", f"aws_launch_template.{name}"
            size = 0 if s.pattern == "scheduled_daily" else s.count
            tag = [{"key": k, "value": v, "propagate_at_launch": True} for k, v in s.tags.items()]
            resources += [
                resource(
                    group,
                    at
                    | {"desired_capacity": size, "min_size": size, "max_size": s.count, "tag": tag}
                    | {"launch_template": [{"version": "$Latest"}], "mixed_instances_policy": []},
                ),
                resource(
                    lt,
                    at
                    | {"instance_type": s.instance_type, "tags": None, "tag_specifications": None},
                ),
            ]
            configs += [
                config(group, {"launch_template": [{"id": refs(f"{lt}.id", lt)}]}),
                config(lt),
            ]
            if s.pattern == "scheduled_daily":
                for suffix, hour, n in (
                    ("up", s.params["start"], s.count),
                    ("down", s.params["end"], 0),
                ):
                    address = f"aws_autoscaling_schedule.{name}_{suffix}"
                    sizes = dict.fromkeys(("min_size", "max_size", "desired_capacity"), n)
                    values = sizes | {"recurrence": f"0 {hour} * * *", "time_zone": "Europe/London"}
                    resources.append(resource(address, at | values))
                    ref = refs(f"{group}.name", group)
                    configs.append(config(address, {"autoscaling_group_name": ref}))
        elif s.kind == "rds":
            address = f"aws_db_instance.{name}"
            values = {"instance_class": s.instance_type, "multi_az": False}
            resources.append(resource(address, at | tags | values))
            configs.append(config(address))
        elif s.kind == "ebs":
            address = f"aws_ebs_volume.{name}"
            values = {"size": s.storage_gb, "type": s.storage_class}
            keys = [f"{address}[{n}]" for n in range(s.count)]
            resources += [resource(k, at | tags | values) for k in keys]
            configs.append(config(address))
        else:
            address = f"aws_s3_bucket.{name}"
            resources.append(resource(address, at | tags | {"bucket": f"eg-{s.resource_id}"}))
            configs.append(config(address))
    return plan(resources=resources, configs=configs)
