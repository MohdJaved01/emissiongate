"""A plan of many resources, made from the corpus of real modules (tests/corpus).

Each corpus plan becomes one module of a larger repository, repeated under other names until there
are enough resources. So the shapes, sizes and references are those of real plans, which matters:
what is slow is finding the resources that others refer to.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import plandocs as d

CORPUS = Path(__file__).parents[1] / "corpus" / "plans"


def _corpus() -> list[dict]:
    return [json.loads(gzip.decompress(p.read_bytes())) for p in sorted(CORPUS.glob("*.json.gz"))]


def _under(name: str, entry: dict) -> dict:
    out = entry | {"address": f"module.{name}.{entry['address']}"}
    module = entry.get("module_address")
    return out | {"module_address": f"module.{name}.{module}" if module else f"module.{name}"}


def big_plan(resources: int) -> dict:
    """At least `resources` managed resources, planned as a pull request that changes them all."""
    plans, changes, calls, providers = _corpus(), [], {}, {}
    count = number = 0
    while count < resources:
        doc = plans[number % len(plans)]
        name = f"m{number}"
        entries = [_under(name, c) for c in doc.get("resource_changes", [])]
        count += sum(e["mode"] == "managed" for e in entries)
        changes += entries
        root = doc["configuration"].get("root_module", {})
        calls[name] = {"source": f"./modules/{name}", "expressions": {}, "module": root}
        providers |= doc["configuration"].get("provider_config", {})
        number += 1
    return {
        "format_version": "1.2",
        "terraform_version": "1.10.6",
        "planned_values": {"root_module": {}},
        "resource_changes": changes,
        "configuration": {"provider_config": providers, "root_module": {"module_calls": calls}},
        "errored": False,
    }


def unsaid_indexes(groups: int) -> dict:
    """Groups and templates made with `count`, each group with the template of its own index. A plan
    does not say which index that is, so each group can mean each template."""
    size = {"desired_capacity": 2, "min_size": 2, "max_size": 2}
    group = size | {"launch_template": [{}], "mixed_instances_policy": []}
    kinds = {"aws_autoscaling_group.g": group, "aws_launch_template.t": {"instance_type": "x"}}
    changes = [
        d.change(f"{address}[{n}]", "create", None, values)
        for n in range(groups)
        for address, values in kinds.items()
    ]
    block = {"id": d.refs("aws_launch_template.t", "count.index")}
    first, second = kinds
    configs = [d.config(first, {"launch_template": [block]}), d.config(second)]
    return d.plan(changes, configs=configs)


def many_groups(groups: int) -> dict:
    """The shape that is hardest to read: Auto Scaling groups that are all new, so that each finds
    its own launch template and its own schedules by reference. Four resources for each group."""
    changes, configs = [], []
    for n in range(groups):
        group, template = f"aws_autoscaling_group.g{n}", f"aws_launch_template.t{n}"
        size = {"desired_capacity": 2, "min_size": 2, "max_size": 2}
        values = size | {"availability_zones": ["eu-west-1a"], "launch_template": [{}]}
        always = {"time_zone": "Europe/London", "end_time": None}
        off = dict.fromkeys(size, 0) | {"recurrence": "0 20 * * *"} | always
        on = size | {"recurrence": "0 8 * * *"} | always
        night, day = (f"aws_autoscaling_schedule.{x}{n}" for x in ("night", "day"))
        changes += [
            d.change(group, "create", None, values | {"mixed_instances_policy": []}),
            d.change(template, "create", None, {"instance_type": "m5.large"}),
            d.change(night, "create", None, off),
            d.change(day, "create", None, on),
        ]
        block = {"id": d.refs(f"{template}.id", template)}
        configs += [
            d.config(group, {"launch_template": [block]}),
            d.config(template),
            *(
                d.config(x, {"autoscaling_group_name": d.refs(f"{group}.name", group)})
                for x in (night, day)
            ),
        ]
    return d.plan(changes, configs=configs)
