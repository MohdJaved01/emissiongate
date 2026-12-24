"""What a resource in a plan runs: which node types, and how many of each (GATE §3). Pure.

`read()` has one reader per resource type. A reader takes only what the plan says. Anything it does
not say is a gap with a name, never a default, and a resource with a gap is "not quantified".
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from emissiongate.core import planjson
from emissiongate.core.fleet import MAX_NODES, MAX_OPTIONS, Nodes
from emissiongate.core.planjson import Instance, Side
from emissiongate.core.projection import HOURS_PER_YEAR, weekly_size

STANDBY = 2  # a Multi-AZ database runs a second instance; CCF counts its compute twice as well
MULTI_AZ_CLUSTER = 3  # a Multi-AZ DB cluster is one writer and two readable standbys


@dataclass
class Runs:
    nodes: tuple[Nodes, ...] = ()
    gaps: list[str] = field(default_factory=list)
    hours_per_year: float = HOURS_PER_YEAR
    schedules: tuple[tuple[str, str, int], ...] = ()
    read: tuple[Instance, ...] = ()  # the other resources its figure comes from
    copies: int = 1  # how many of the instances do the same work twice: a database and its standby
    first_version: bool = False  # its type is right only if the group is new (planjson.FIRST)


def number(value: Any, whole: bool = True) -> float | None:
    """A finite number from 0 to a sane maximum, else None (unknown)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not 0 <= value <= MAX_NODES or not math.isfinite(value):
        return None
    return None if whole and value != int(value) else value


def text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _block(values: dict, name: str) -> dict:
    """The one nested block of this name, or {}."""
    found = values.get(name)
    ok = isinstance(found, list) and len(found) == 1 and isinstance(found[0], dict)
    return found[0] if ok else {}


def _one(type_: Any, count: Any, gap: str, of: str) -> Runs:
    """One type, and how many of it. `gap` and `of` name the two in a plan."""
    t, n = text(type_), number(count)
    gaps = ([gap] if t is None else []) + ([of] if n is None else [])
    return Runs((Nodes(((t, int(n)),)),), []) if t and n is not None else Runs((), gaps)


# ---- EC2 ----


def _server(i: Instance, side: Side) -> Runs:
    """An EC2 instance: its own type, or its launch template's."""
    itype = text(i.values.get("instance_type"))
    if itype:
        return _one(itype, 1, "instance_type", "")
    return _from_template(i, side, "instance_type", 1, "")


def _from_template(i: Instance, side: Side, own: str, count: Any, of: str) -> Runs:
    """The type of its launch template, for one whose `own` type is not set."""
    if own not in i.values and not planjson.is_null(i, own, side):
        return _one(None, count, own, of)
    template, note = planjson.launch_template(i, side)
    out = _one(template.values.get("instance_type") if template else None, count, own, of)
    out.read = (template,) if template and out.nodes else ()
    out.first_version = note == planjson.FIRST
    return out


def _within_bounds(values: dict, gaps: list[str]) -> int | None:
    """The size an Auto Scaling group runs at. AWS keeps it within the minimum and the maximum, also
    when only a bound changes; in real state `desired_capacity` is then still the old one."""
    names = ("desired_capacity", "min_size", "max_size")
    desired, low, high = (number(values.get(k)) for k in names)
    gaps += [k for k, x in zip(names, (desired, low, high), strict=True) if x is None]
    if desired is None and low is not None and low == high:  # there is only one size it can have
        gaps.remove("desired_capacity")
        return int(low)
    if desired is None or low is None or high is None:
        return None
    return int(min(max(desired, low), high))


def _written(i: Instance, name: str, side: Side) -> bool:
    return side.config is not None and side.config.expression(i, name) is not None


def _scheduled(
    group: Instance, actions: list[Instance], side: Side
) -> tuple[tuple[tuple[str, str, int], ...], int | None, float]:
    """(schedules, largest size, hours per year at it); ValueError when the week is not known.

    While a schedule applies, its size is the group's size. The desired capacity in real state is
    only what it happened to be when the plan ran: 0 at night. A size outside the bounds that then
    hold is not what the group would run at, so it is not known. An action without a recurrence
    happens once. The next one in the week undoes it, so it is no part of a full year.
    """
    weekly = [a for a in actions if a.values.get("recurrence")]
    once = [a for a in actions if "recurrence" in a.values and a not in weekly]
    if len(weekly) + len(once) != len(actions) or (once and not weekly):
        raise ValueError("when the size changes is not known")
    actions = weekly
    bounds = [[a.values.get(k) for a in actions] for k in ("min_size", "max_size")]
    for n, key in enumerate(("min_size", "max_size")):
        if all(x == -1 for x in bounds[n]):  # no action changes this one, so the group's own holds
            bounds[n] = [group.values.get(key)] * len(actions)
    found = []
    for a, low, high in zip(actions, *bounds, strict=True):
        size, low, high = (number(x) for x in (a.values.get("desired_capacity"), low, high))
        if size is None or low is None or high is None or not low <= size <= high:
            raise ValueError("the scheduled size is not known")
        ends = a.values.get("end_time")
        if ends or ("end_time" not in a.values and _written(a, "end_time", side)):
            raise ValueError("the schedule ends")
        found.append((str(a.values.get("recurrence")), str(a.values.get("time_zone")), int(size)))
    schedules = tuple(sorted(found))
    if len({s[1] for s in schedules}) > 1:
        raise ValueError("the times are in different time zones")
    if not schedules:
        return (), None, HOURS_PER_YEAR
    size, hours = weekly_size(list(schedules))
    return schedules, size, hours


class Requirements(ValueError):
    """The types are not listed: AWS picks them from what the group asks for (vCPU, memory)."""


def _listed(policy: dict) -> list[tuple[str, int]]:
    """(type, weight) of the overrides of a mixed instances policy; empty when there are none, and
    then the group runs its template's type. ValueError when one is not known."""
    template = _block(policy, "launch_template")
    if "override" not in template:
        raise ValueError
    overrides = template["override"] or []
    if not isinstance(overrides, list) or not all(isinstance(o, dict) for o in overrides):
        raise ValueError
    out = []
    for o in overrides[:MAX_OPTIONS]:
        if o.get("instance_requirements"):
            raise Requirements
        if "weighted_capacity" not in o:
            raise ValueError
        itype, weight = text(o.get("instance_type")), o["weighted_capacity"] or 1
        weight = int(weight) if isinstance(weight, str) and weight.isdigit() else weight
        if itype is None or not number(weight):
            raise ValueError
        out.append((itype, int(weight)))
    if len(overrides) > MAX_OPTIONS:
        raise ValueError
    return list(dict.fromkeys(out))


def _group(i: Instance, side: Side) -> Runs:
    """An Auto Scaling group: the types of its policy, else its template's or its launch
    configuration's; as many as its schedules say, else its desired capacity within its bounds."""
    v = i.values
    out = Runs()
    policy = _block(v, "mixed_instances_policy")
    listed: list[tuple[str, int]] = []
    source: Instance | None = None
    try:
        listed = _listed(policy) if policy else []
        if not listed:
            if v.get("launch_configuration") or (
                "launch_configuration" not in v and _written(i, "launch_configuration", side)
            ):
                source, unknown = planjson.launch_configuration(i, side), "launch configuration"
            else:
                source, unknown = planjson.launch_template(i, side)
            itype = text(source.values.get("instance_type")) if source else None
            if source and source.values.get("instance_requirements"):
                raise Requirements
            if source is None or itype is None:
                out.gaps.append((None if source else unknown) or "instance_type")
                source = None
            else:
                listed = [(itype, 1)]
                out.first_version = unknown == planjson.FIRST
    except Requirements:
        out.gaps.append("instance types: they are chosen by requirements, not listed")
    except ValueError:
        out.gaps.append("mixed instances policy")

    sizes: list[str] = []
    desired = _within_bounds(v, sizes)
    actions, unclear = planjson.schedules(side)
    applied = actions.get(i.address, [])
    try:
        if i.address in unclear:
            raise ValueError("a schedule may apply")
        out.schedules, size, out.hours_per_year = _scheduled(i, applied, side)
    except ValueError:
        applied, size = [], None
        out.gaps.append("schedule")
    if size is None:  # else a schedule sets the size, whatever the group says
        out.gaps += sizes
        size = desired
    weighted = any(w != 1 for _, w in listed)
    if weighted and (applied or v.get("desired_capacity_type") not in (None, "", "units")):
        out.gaps.append("weighted capacity")
    if listed and size is not None:
        out.nodes = (Nodes(tuple((t, math.ceil(size / w)) for t, w in listed)),)
    out.read = tuple(x for x in (source, *applied) if x is not None)
    return out


def _node_group(i: Instance, side: Side) -> Runs:
    """An EKS managed node group: the types it lists, else its launch template's."""
    listed = i.values.get("instance_types")
    count = _block(i.values, "scaling_config").get("desired_size")
    if isinstance(listed, list) and listed:
        types = [text(t) for t in listed]
        n = number(count)
        gaps = (["instance_types"] if None in types or len(types) > MAX_OPTIONS else []) + (
            ["desired_size"] if n is None else []
        )
        if gaps or n is None:
            return Runs((), gaps)
        return Runs((Nodes(tuple((t, int(n)) for t in dict.fromkeys(types) if t)),))
    return _from_template(i, side, "instance_types", count, "desired_size")


# ---- containers ----

_SIZE = re.compile(r"([0-9]*\.?[0-9]+) ?(vcpu|gb)?", re.I)


def _texts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _units(value: Any) -> int | None:
    """A task's CPU units or MiB: `1024`, `1 vCPU` and `1 GB` are the same number."""
    m = _SIZE.fullmatch(value) if isinstance(value, str) and len(value) < 20 else None
    n = float(m[1]) * (1024 if m[2] else 1) if m else 0
    return int(n) if 0 < n < 10_000_000 and n == int(n) else None


ELSEWHERE = "it runs on instances that are counted themselves"  # so it has no figure of its own


def _service(i: Instance, side: Side) -> Runs:
    """An ECS service on Fargate: as many tasks as it asks for, of its task definition's size. On
    EC2 its tasks run on instances that are counted themselves, so it has no figure of its own."""
    v = i.values
    strategy = v.get("capacity_provider_strategy")
    # A provider whose name is only known after apply is one that this plan makes, so not Fargate.
    providers = {
        s.get("capacity_provider", "made here") if isinstance(s, dict) else None
        for s in (strategy if isinstance(strategy, list) else [])
    }
    ours = {p for p in providers if isinstance(p, str) and p.startswith("FARGATE")}
    kind = "FARGATE" if providers and ours == providers else text(v.get("launch_type"))
    daemon = v.get("scheduling_strategy") == "DAEMON"  # one on each instance, so never on Fargate
    if daemon or (providers and not ours and None not in providers):
        kind = "EC2"
    task = planjson.task_definition(i, side)
    allowed = task.values.get("requires_compatibilities") if task else None
    allowed = set(allowed) if _texts(allowed) else set()
    if "MANAGED_INSTANCES" in allowed and kind != "FARGATE":  # AWS's own, and in no plan
        return Runs((), ["the instances ECS manages"])
    if (
        kind is None and not strategy and len(allowed) == 1
    ):  # the cluster decides, but has no choice
        kind = next(iter(allowed))
    if kind in ("EC2", "EXTERNAL"):
        return Runs((), [ELSEWHERE])
    if kind != "FARGATE":
        return Runs((), ["launch type"])
    if task is None:
        return Runs((), ["task definition"])
    cpu, mib = _units(task.values.get("cpu")), _units(task.values.get("memory"))
    arm = _block(task.values, "runtime_platform").get("cpu_architecture") == "ARM64"
    size = f"fargate{'-arm64' if arm else ''}.{cpu}-{mib}" if cpu and mib else None
    out = _one(size, v.get("desired_count"), "task size", "desired_count")
    out.read = (task,) if out.nodes else ()
    return out


# ---- databases, caches, search, streams, warehouses ----


def _database(i: Instance, side: Side) -> Runs:
    out = _one(i.values.get("instance_class"), 1, "instance_type", "")
    standby = i.values.get("multi_az")
    if not isinstance(standby, bool):
        omitted = "multi_az" not in i.values and side.config and side.config.omits(i, "multi_az")
        if not omitted:
            out.gaps.append("whether it has a Multi-AZ standby")
        standby = False
    if standby:
        out.nodes, out.copies = tuple(g.times(STANDBY) for g in out.nodes), STANDBY
    return out


def _cluster_member(i: Instance, side: Side) -> Runs:
    if i.values.get("instance_class") == "db.serverless":
        return Runs((), ["a serverless capacity, which follows the load"])
    return _one(i.values.get("instance_class"), 1, "instance_type", "")


def _database_cluster(i: Instance, side: Side) -> Runs | None:
    """A Multi-AZ DB cluster has instances of its own. An Aurora cluster has none: its members are
    resources themselves."""
    name = "db_cluster_instance_class"
    if not i.values.get(name) and (name in i.values or not _written(i, name, side)):
        return None
    return _one(i.values.get(name), MULTI_AZ_CLUSTER, "instance_type", "")


def _cache(i: Instance, side: Side) -> Runs:
    group = "replication_group_id"
    unknown = group not in i.values and not planjson.is_null(i, group, side)
    if i.values.get(group) or (unknown and side.of("aws_elasticache_replication_group")):
        return Runs((), ["whether its replication group counts it"])
    return _one(i.values.get("node_type"), i.values.get("num_cache_nodes"), "node_type", "nodes")


def _cache_group(i: Instance, side: Side) -> Runs:
    """A replication group: so many clusters, or shards with replicas. A plan has both, and the one
    the code does not set is still the old number. So the one that is set counts, and if that is
    not clear, they must agree."""
    v = i.values
    clusters, shards, replicas = (
        number(v.get(k))
        for k in ("num_cache_clusters", "num_node_groups", "replicas_per_node_group")
    )
    product = shards * (1 + replicas) if shards is not None and replicas is not None else None
    flat = _written(i, "num_cache_clusters", side)
    sharded = _written(i, "num_node_groups", side) or _written(i, "replicas_per_node_group", side)
    if flat != sharded:
        count = clusters if flat else product
    elif clusters is None or clusters == product:
        count = product
    else:  # half of the other two may be a new number that is not known yet
        count = clusters if shards is None and replicas is None else None
    return _one(v.get("node_type"), count, "node_type", "number of nodes")


def _search(i: Instance, side: Side) -> Runs:
    """A search domain: data nodes, and dedicated master and warm nodes if it has them."""
    c = _block(i.values, "cluster_config")
    if not c:
        return Runs((), ["cluster_config"])
    nodes, gaps = [], []
    for role, name in (("data", "instance"), ("masters", "dedicated_master"), ("warm", "warm")):
        switch = f"{name}_enabled"
        if role != "data" and switch in c and not c[switch]:
            continue
        if role != "data" and c.get(switch) is not True:
            gaps.append(switch)
            continue
        found = _one(c.get(f"{name}_type"), c.get(f"{name}_count"), f"{name}_type", f"{name}_count")
        gaps += found.gaps
        nodes += [Nodes(g.options, role) for g in found.nodes]
    written = side.config.expression(i, "cluster_config") if side.config else None
    if "node_options" not in c and "node_options" in planjson.nested(written):
        gaps.append("node_options")
    others = [
        (o.get("node_type"), _block(o, "node_config")) if isinstance(o, dict) else (None, {})
        for o in (c.get("node_options") or [])
    ]
    for role, node in others:
        if role == "coordinator" and node.get("enabled") is False:
            continue
        if role == "coordinator" and node.get("enabled") is not True:
            gaps.append("coordinator enabled")
        found = _one(node.get("type"), node.get("count"), "coordinator type", "coordinator count")
        gaps += found.gaps if role == "coordinator" else ["node_options"]
        nodes += [Nodes(g.options, "coordinators") for g in found.nodes]
    if len(others) > 1:
        gaps.append("node_options")
    return Runs(() if gaps else tuple(nodes), gaps)


def _brokers(i: Instance, side: Side) -> Runs:
    v = i.values
    broker = _block(v, "broker_node_group_info")
    name = "number_of_broker_nodes"
    return _one(broker.get("instance_type"), v.get(name), "instance_type", name)


def _warehouse(i: Instance, side: Side) -> Runs:
    v = i.values
    single = v.get("cluster_type") == "single-node"
    count = 1 if single else v.get("number_of_nodes")
    return _one(v.get("node_type"), count, "node_type", "number_of_nodes")


def _endpoint(i: Instance, side: Side) -> Runs:
    """A SageMaker endpoint: the instances of every variant in its configuration."""
    found = planjson.endpoint_configuration(i, side)
    if found is None:
        return Runs((), ["endpoint configuration"])
    names = ("production_variants", "shadow_production_variants")
    nodes, gaps = [], [k.replace("_", " ") for k in names if k not in found.values]
    for n, v in enumerate(x for k in names for x in (found.values.get(k) or [])):
        if v.get("serverless_config"):
            gaps.append("serverless: it depends on use")
            continue
        one = _one(
            v.get("instance_type"), v.get("initial_instance_count"), "instance_type", "count"
        )
        gaps += one.gaps
        nodes += [Nodes(g.options, f"v{'abcdefghijklmnopqrstuvwxyz'[n % 26]}") for g in one.nodes]
    if len({g.role for g in nodes}) != len(nodes) or not (nodes or gaps):
        gaps.append("production variants")
    return Runs(tuple(nodes) if not gaps else (), sorted(set(gaps)), read=(found,))


READERS: dict[str, Callable[[Instance, Side], Runs | None]] = {
    "aws_autoscaling_group": _group,
    "aws_instance": _server,
    "aws_spot_instance_request": _server,
    "aws_eks_node_group": _node_group,
    "aws_ecs_service": _service,
    "aws_db_instance": _database,
    "aws_rds_cluster": _database_cluster,
    "aws_rds_cluster_instance": _cluster_member,
    "aws_docdb_cluster_instance": _cluster_member,
    "aws_neptune_cluster_instance": _cluster_member,
    "aws_elasticache_cluster": _cache,
    "aws_elasticache_replication_group": _cache_group,
    "aws_opensearch_domain": _search,
    "aws_elasticsearch_domain": _search,
    "aws_msk_cluster": _brokers,
    "aws_redshift_cluster": _warehouse,
    "aws_sagemaker_endpoint": _endpoint,
}

# Their energy follows how much they are used, and a plan does not say that.
USAGE_BASED = frozenset(
    {
        "aws_lambda_function",
        "aws_s3_bucket",
        "aws_elasticache_serverless_cache",
        "aws_redshiftserverless_workgroup",
    }
)


def read(i: Instance, side: Side) -> Runs | None:
    """What `i` runs, or None when it runs nothing."""
    reader = READERS.get(i.type)
    return reader(i, side) if reader else None
