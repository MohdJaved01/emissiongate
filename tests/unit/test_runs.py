"""What each resource type runs, read from a plan (GATE §3), and what is missing."""

from __future__ import annotations

import plandocs as d
import pytest

from emissiongate.agents.diff_collector import Unit, compare, view
from emissiongate.core import fleet, planjson, runs


def unit(address: str, values: dict, *more: dict, configs: list | None = None) -> Unit:
    doc = d.plan([d.change(address, "create", None, values), *more], configs=configs)
    sides = planjson.changes(planjson.load(d.raw(doc)))
    return compare(view(sides.before), view(sides.after)).after[address]


def said(u: Unit) -> str:
    """`4*m5.large`, or what is missing."""
    return "; ".join(u.missing) or fleet.text(u.nodes) or f"{u.count}*{u.instance_type}"


def made(address: str, values: dict) -> dict:
    return d.change(address, "create", None, values)


# --- groups ----

SPEC = {"launch_template_specification": [{"launch_template_id": "lt-0synthetic", "version": "3"}]}


def mixed(*overrides: dict, size: int = 4, **group: object) -> dict:
    policy = [{"launch_template": [SPEC | {"override": list(overrides)}]}]
    return d.asg(size, launch_template=[], mixed_instances_policy=policy, **group)


T = {"instance_type": "m5.large", "weighted_capacity": ""}
A = {"instance_type": "m5a.large", "weighted_capacity": ""}


@pytest.mark.parametrize(
    ("values", "runs"),
    [
        (mixed(T), "4*m5.large"),
        (mixed(T, A, T), "4*m5.large|4*m5a.large"),
        (mixed(), "4*m5.2xlarge"),  # its template's
        (
            mixed(
                T | {"weighted_capacity": "1"},
                {"instance_type": "c5.2xlarge", "weighted_capacity": "3"},
            ),
            "4*m5.large|2*c5.2xlarge",
        ),
        (
            mixed(T, T | {"instance_requirements": [{"vcpu_count": [{"min": 2}]}]}),
            "instance types: they are chosen by requirements, not listed",
        ),
        (mixed(T, {"instance_type": None}), "mixed instances policy"),
        (mixed(T | {"weighted_capacity": "x"}), "mixed instances policy"),
        (mixed({"instance_type": "m5.large"}), "mixed instances policy"),  # the weight is unknown
        (mixed(T | {"weighted_capacity": "2"}, desired_capacity_type="vcpu"), "weighted capacity"),
    ],
)
def test_a_mixed_instances_policy(values: dict, runs: str) -> None:
    u = unit("aws_autoscaling_group.web", values, made("aws_launch_template.t", d.template()))
    assert said(u) == runs


def test_instances_of_a_mixed_group_are_added_up() -> None:
    two = [made(f"aws_autoscaling_group.web[{n}]", mixed(T, A)) for n in range(2)]
    doc = d.plan(two)
    sides = planjson.changes(planjson.load(d.raw(doc)))
    c = compare(view(sides.before), view(sides.after))
    assert said(c.after["aws_autoscaling_group.web"]) == "8*m5.large|8*m5a.large"


@pytest.mark.parametrize("name", ["lc-1", None])
def test_a_launch_configuration(name: str | None) -> None:
    values = d.asg(3, launch_template=[], launch_configuration=name)
    lc = {"instance_type": "c5.large"} | ({"name": name} if name else {})
    if name is None:
        del values["launch_configuration"]
    where = d.refs("aws_launch_configuration.l.name", "aws_launch_configuration.l")
    cfg = [d.config("aws_autoscaling_group.web", {"launch_configuration": where})]
    more = [made("aws_launch_configuration.l", lc)]
    assert said(unit("aws_autoscaling_group.web", values, *more, configs=cfg)) == "3*c5.large"


def test_one_size_it_can_have_is_known() -> None:
    more = made("aws_launch_template.t", d.template())
    v = d.asg(None, min_size=2, max_size=2)
    assert said(unit("aws_autoscaling_group.web", v, more)) == "2*m5.2xlarge"
    v = d.asg(None, min_size=2, max_size=3)
    assert said(unit("aws_autoscaling_group.web", v, more)) == "desired_capacity"


def test_a_server_can_have_its_type_from_a_template() -> None:
    v = {"launch_template": [{"id": "lt-0synthetic", "version": "3"}]}
    more = made("aws_launch_template.t", d.template())
    assert said(unit("aws_instance.a", v, more)) == "1*m5.2xlarge"
    assert said(unit("aws_instance.a", v)) == "instance_type"


def nodes(size: object = 3, **values: object) -> dict:
    return {"scaling_config": [{"desired_size": size, "min_size": 1, "max_size": 9}]} | values


@pytest.mark.parametrize(
    ("values", "runs"),
    [
        (nodes(instance_types=["m6i.large"]), "3*m6i.large"),
        (nodes(instance_types=["m6i.large", "m5.large"]), "3*m6i.large|3*m5.large"),
        (nodes(launch_template=[{"id": "lt-0synthetic", "version": "3"}]), "3*m5.2xlarge"),
        (nodes(), "instance_types"),  # AWS has a default, and a plan does not say it
        (nodes(None, instance_types=["m6i.large"]), "desired_size"),
        ({"instance_types": ["m6i.large"]}, "desired_size"),
    ],
)
def test_an_eks_node_group(values: dict, runs: str) -> None:
    more = made("aws_launch_template.t", d.template())
    assert said(unit("aws_eks_node_group.n", values, more)) == runs


# --- containers ----

TASK = {"family": "web", "cpu": "1024", "memory": "2048", "requires_compatibilities": ["FARGATE"]}
SERVICE = d.config(
    "aws_ecs_service.s",
    {"task_definition": d.refs("aws_ecs_task_definition.t.arn", "aws_ecs_task_definition.t")},
)


def service(task: dict, **values: object) -> tuple[dict, dict]:
    return {"desired_count": 2} | values, made("aws_ecs_task_definition.t", TASK | task)


@pytest.mark.parametrize(
    ("task", "values", "runs"),
    [
        ({}, {"launch_type": "FARGATE"}, "2*fargate.1024-2048"),
        ({"cpu": ".5 vCPU", "memory": "1 GB"}, {"launch_type": "FARGATE"}, "2*fargate.512-1024"),
        ({"cpu": None}, {"launch_type": "FARGATE"}, "task size"),
        ({}, {}, "2*fargate.1024-2048"),  # it can run nowhere else
        ({"requires_compatibilities": []}, {}, "launch type"),
        ({"requires_compatibilities": ["EC2", "FARGATE"]}, {}, "launch type"),
        ({"requires_compatibilities": ["MANAGED_INSTANCES"]}, {}, "the instances ECS manages"),
        ({}, {"launch_type": "FARGATE", "desired_count": None}, "desired_count"),
        (
            {"runtime_platform": [{"cpu_architecture": "ARM64"}]},
            {"capacity_provider_strategy": [{"capacity_provider": "FARGATE_SPOT", "weight": 1}]},
            "2*fargate-arm64.1024-2048",
        ),
        (
            {},
            {"capacity_provider_strategy": [{"capacity_provider": "FARGATE"}, {"weight": 1}]},
            "launch type",
        ),
    ],
)
def test_an_ecs_service(task: dict, values: dict, runs: str) -> None:
    v, more = service(task, **values)
    assert said(unit("aws_ecs_service.s", v, more, configs=[SERVICE])) == runs


@pytest.mark.parametrize(
    ("task", "values"),
    [
        ({}, {"launch_type": "EC2"}),
        ({"requires_compatibilities": ["EC2"]}, {}),
        ({}, {"capacity_provider_strategy": [{"capacity_provider": "my-ec2"}]}),
        ({}, {"capacity_provider_strategy": [{"weight": 1}]}),  # made by this plan
        ({}, {"scheduling_strategy": "DAEMON"}),
    ],
)
def test_tasks_on_ec2_are_counted_with_their_instances(task: dict, values: dict) -> None:
    v, more = service(task, **values)
    doc = d.plan([made("aws_ecs_service.s", v), more], configs=[SERVICE])
    sides = planjson.changes(planjson.load(d.raw(doc)))
    c = compare(view(sides.before), view(sides.after))
    assert not c.after
    assert {(x.address, x.carbon_relevant) for x in c.changes} == {
        ("aws_ecs_service.s", False),
        ("aws_ecs_task_definition.t", False),
    }


@pytest.mark.parametrize("turned", [False, True])
def test_a_service_that_moves_between_fargate_and_ec2_is_no_saving(turned: bool) -> None:
    """It still runs. On EC2 it adds to the load of instances that are counted themselves."""
    sides = [service({}, launch_type=kind)[0] for kind in ("FARGATE", "EC2")][
        :: -1 if turned else 1
    ]
    task = service({})[1]["change"]["after"]
    doc = d.plan(
        [
            d.change("aws_ecs_service.s", "delete/create", *sides),
            d.change("aws_ecs_task_definition.t", "no-op", task, task),
        ],
        configs=[SERVICE],
    )
    both = planjson.changes(planjson.load(d.raw(doc)))
    c = compare(view(both.before), view(both.after))
    (change,) = [x for x in c.changes if x.address == "aws_ecs_service.s"]
    assert (change.change, change.carbon_relevant) == ("changed", True)
    there = (c.after if not turned else c.before)["aws_ecs_service.s"]
    assert there.missing == (runs.ELSEWHERE,)


def _services(before: dict[str, dict], after: dict[str, dict]) -> tuple[dict, dict]:
    """(rows, changes) for the instances of one `for_each` service."""
    task = service({})[1]["change"]["after"] | {"arn": "task:1"}
    rows = [d.change("aws_ecs_task_definition.t", "no-op", task, task)]
    for key in sorted(before | after):
        sides = [
            service({}, task_definition="task:1", arn=d.arn("ecs", "eu-west-1", "s"), **x[key])[0]
            if key in x
            else None
            for x in (before, after)
        ]
        kind = "create" if sides[0] is None else "update"
        rows.append(d.change(f'aws_ecs_service.s["{key}"]', kind, *sides))
    both = planjson.changes(planjson.load(d.raw(d.plan(rows, configs=[SERVICE]))))
    c = compare(view(both.before), view(both.after))
    return c.after, {x.address: (x.change, x.carbon_relevant) for x in c.changes}


FARGATE, EC2 = {"launch_type": "FARGATE"}, {"launch_type": "EC2"}
A_, B_ = 'aws_ecs_service.s["a"]', 'aws_ecs_service.s["b"]'


def test_one_of_several_services_moves_to_ec2() -> None:
    after, changes = _services({"a": FARGATE, "b": FARGATE}, {"a": EC2, "b": FARGATE})
    assert after[A_].missing == (runs.ELSEWHERE,) and not after[B_].missing
    assert changes == {A_: ("changed", True), B_: ("unchanged", False)}


def test_a_change_to_one_that_has_no_figure_is_listed_beside_one_that_has() -> None:
    more = EC2 | {"desired_count": 200}
    _, changes = _services({"a": FARGATE, "b": EC2}, {"a": FARGATE, "b": more})
    assert changes[B_] == ("changed", False)


def test_a_new_service_beside_one_on_ec2_has_a_figure() -> None:
    after, changes = _services({"a": EC2}, {"a": EC2, "b": FARGATE})
    assert [u.missing for u in after.values()] == [()]
    assert ("added", True) in changes.values()


def test_a_task_from_elsewhere_is_missing() -> None:
    v = {"desired_count": 2, "launch_type": "FARGATE", "task_definition": "other:7"}
    assert said(unit("aws_ecs_service.s", v)) == "task definition"


# --- databases, caches, search, streams, warehouses, models ----

DOMAIN = {"instance_type": "r6g.large.search", "instance_count": 3}
MASTERS = {
    "dedicated_master_enabled": True,
    "dedicated_master_type": "m6g.large.search",
    "dedicated_master_count": 3,
}
OFF = {"dedicated_master_enabled": False, "warm_enabled": None}


def coordinators(**node: object) -> dict:
    return {"node_options": [{"node_type": "coordinator", "node_config": [node]}]}


@pytest.mark.parametrize(
    ("tf_type", "values", "runs"),
    [
        ("aws_rds_cluster_instance", {"instance_class": "db.r6g.large"}, "1*db.r6g.large"),
        (
            "aws_rds_cluster_instance",
            {"instance_class": "db.serverless"},
            "a serverless capacity, which follows the load",
        ),
        ("aws_docdb_cluster_instance", {"instance_class": "db.r5.large"}, "1*db.r5.large"),
        ("aws_neptune_cluster_instance", {}, "instance_type"),
        ("aws_rds_cluster", {"db_cluster_instance_class": "db.m5d.large"}, "3*db.m5d.large"),
        (
            "aws_elasticache_cluster",
            {"node_type": "cache.t4g.small", "num_cache_nodes": 2},
            "2*cache.t4g.small",
        ),
        ("aws_elasticache_cluster", {"num_cache_nodes": 2}, "node_type"),
        (
            "aws_elasticache_replication_group",
            {"node_type": "cache.r7g.large", "num_node_groups": 2, "replicas_per_node_group": 3},
            "8*cache.r7g.large",
        ),
        (
            "aws_elasticache_replication_group",
            {"node_type": "cache.r7g.large", "num_cache_clusters": 3},
            "3*cache.r7g.large",
        ),
        (
            "aws_elasticache_replication_group",
            {"node_type": "cache.r7g.large", "num_node_groups": 2},
            "number of nodes",
        ),
        ("aws_opensearch_domain", {"cluster_config": [DOMAIN | OFF]}, "3*r6g.large.search"),
        (
            "aws_elasticsearch_domain",
            {"cluster_config": [DOMAIN | OFF | MASTERS]},
            "data:3*r6g.large.search+masters:3*m6g.large.search",
        ),
        (
            "aws_opensearch_domain",
            {"cluster_config": [DOMAIN]},
            "dedicated_master_enabled; warm_enabled",
        ),
        ("aws_opensearch_domain", {}, "cluster_config"),
        (
            "aws_opensearch_domain",
            {
                "cluster_config": [
                    DOMAIN | OFF | coordinators(enabled=True, count=20, type="m6g.large.search")
                ]
            },
            "data:3*r6g.large.search+coordinators:20*m6g.large.search",
        ),
        (
            "aws_opensearch_domain",
            {"cluster_config": [DOMAIN | OFF | coordinators(count=20, type="m6g.large.search")]},
            "coordinator enabled",
        ),
        (
            "aws_opensearch_domain",
            {"cluster_config": [DOMAIN | OFF | coordinators(enabled=False)]},
            "3*r6g.large.search",
        ),
        (
            "aws_opensearch_domain",
            {"cluster_config": [DOMAIN | OFF | coordinators(enabled=True, count=20)]},
            "coordinator type",
        ),
        (
            "aws_opensearch_domain",
            {"cluster_config": [DOMAIN | OFF | {"node_options": [{"node_type": "new"}]}]},
            "node_options",
        ),
        (
            "aws_elasticache_cluster",
            {
                "node_type": "cache.t4g.small",
                "num_cache_nodes": 1,
                "replication_group_id": "sessions",
            },
            "whether its replication group counts it",
        ),
        (
            "aws_msk_cluster",
            {
                "number_of_broker_nodes": 3,
                "broker_node_group_info": [{"instance_type": "kafka.m5.large"}],
            },
            "3*kafka.m5.large",
        ),
        (
            "aws_redshift_cluster",
            {"node_type": "ra3.xlplus", "number_of_nodes": 2, "cluster_type": "multi-node"},
            "2*ra3.xlplus",
        ),
        (
            "aws_redshift_cluster",
            {"node_type": "ra3.large", "cluster_type": "single-node"},
            "1*ra3.large",
        ),
    ],
)
def test_managed_services(tf_type: str, values: dict, runs: str) -> None:
    assert said(unit(f"{tf_type}.a", values)) == runs


@pytest.mark.parametrize(
    ("written", "says"),
    [
        (("num_node_groups", "replicas_per_node_group"), "40*cache.r7g.large"),
        (("num_cache_clusters",), "4*cache.r7g.large"),
        ((), "number of nodes"),
        (("num_cache_clusters", "num_node_groups"), "number of nodes"),
    ],
)
def test_a_cache_group_has_the_number_its_code_sets(written: tuple, says: str) -> None:
    """20 shards with a replica are 40 nodes, but the plan still has the 4 of before beside them."""
    values = {
        "node_type": "cache.r7g.large",
        "num_cache_clusters": 4,
        "num_node_groups": 20,
        "replicas_per_node_group": 1,
    }
    address = "aws_elasticache_replication_group.a"
    config = d.config(address, {k: {"constant_value": values[k]} for k in written})
    assert said(unit(address, values, configs=[config])) == says


def test_half_of_a_new_number_of_nodes_is_not_the_old_one() -> None:
    values = {"node_type": "cache.r7g.large", "num_cache_clusters": 4, "num_node_groups": 20}
    assert said(unit("aws_elasticache_replication_group.a", values)) == "number of nodes"


def test_an_aurora_cluster_runs_nothing_itself() -> None:
    doc = d.plan([made("aws_rds_cluster.a", {"db_cluster_instance_class": None})])
    sides = planjson.changes(planjson.load(d.raw(doc)))
    assert not view(sides.after).units


VARIANT = {"instance_type": "ml.g5.xlarge", "initial_instance_count": 2}


@pytest.mark.parametrize(
    ("variants", "expected"),
    [
        ([{"instance_type": "ml.g5.xlarge", "initial_instance_count": 2}], "2*ml.g5.xlarge"),
        (
            [
                {"instance_type": "ml.g5.xlarge", "initial_instance_count": 2},
                {"instance_type": "ml.m5.large", "initial_instance_count": 1},
            ],
            "va:2*ml.g5.xlarge+vb:1*ml.m5.large",
        ),
        ([{"serverless_config": [{"max_concurrency": 5}]}], "serverless: it depends on use"),
        ([], "production variants"),
    ],
)
def test_a_sagemaker_endpoint(variants: list, expected: str) -> None:
    more = made(
        "aws_sagemaker_endpoint_configuration.c",
        {"name": "c", "production_variants": variants, "shadow_production_variants": []},
    )
    assert said(unit("aws_sagemaker_endpoint.e", {"endpoint_config_name": "c"}, more)) == expected


def test_a_variant_that_is_not_known_is_missing() -> None:
    values = {"name": "c", "production_variants": [VARIANT]}
    more = made("aws_sagemaker_endpoint_configuration.c", values)
    u = unit("aws_sagemaker_endpoint.e", {"endpoint_config_name": "c"}, more)
    assert u.missing == ("shadow production variants",)


def test_a_long_number_is_read_quickly() -> None:
    assert runs._units("9" * 1_000_000 + "x") is None
