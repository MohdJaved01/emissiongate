"""Plan JSON into comparable units (ADR-0031): modules, for_each, real state, two versions of a
launch template. No tofu needed: the documents have the shape `tofu show -json` writes."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import plandocs as d
import pytest

from emissiongate.agents.diff_collector import compare, view
from emissiongate.contracts import ResourceChange
from emissiongate.core import planjson

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "plans"
WEB = "aws_autoscaling_group.web"


def one(doc: dict) -> tuple[dict, list[ResourceChange]]:
    """Units of both sides of one plan, and its changes."""
    sides = planjson.changes(planjson.load(d.raw(doc)))
    c = compare(view(sides.before), view(sides.after))
    return {"before": c.before, "after": c.after}, c.changes


def two(base: dict, head: dict) -> tuple[dict, list[ResourceChange]]:
    c = compare(*(view(planjson.planned(planjson.load(d.raw(p)))) for p in (base, head)))
    return {"before": c.before, "after": c.after}, c.changes


def scaled(before: int, after: int) -> dict:
    return d.plan(
        [
            d.change(WEB, "update", d.asg(before), d.asg(after)),
            d.change("aws_launch_template.t", "no-op", d.template(), d.template()),
        ],
        configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
    )


# --- one plan against real state ----


def test_a_changed_fleet_is_read_from_resource_changes() -> None:
    sides, changes = one(scaled(6, 10))
    b, a = sides["before"][WEB], sides["after"][WEB]
    assert (b.instance_type, b.count, b.region) == ("m5.2xlarge", 6, "eu-west-1")
    assert (a.instance_type, a.count, a.region) == ("m5.2xlarge", 10, "eu-west-1")
    assert not b.missing and not a.missing
    assert [(c.address, c.change, c.carbon_relevant) for c in changes] == [(WEB, "changed", True)]


@pytest.mark.parametrize(
    ("actions", "kinds"),
    [
        ("create", ["added"]),
        ("delete", ["removed"]),
        ("update", ["changed"]),
        ("delete/create", ["changed"]),
        ("create/delete", ["changed"]),
        ("no-op", ["unchanged"]),
    ],
)
def test_every_action_gives_the_right_sides(actions: str, kinds: list[str]) -> None:
    small, large = {"instance_type": "m5.large"}, {"instance_type": "m5.2xlarge"}
    after = {"no-op": small, "delete": None}.get(actions, large)
    before = None if actions == "create" else small
    _, changes = one(d.plan([d.change("aws_instance.a", actions, before, after)]))
    assert [c.change for c in changes] == kinds


def test_a_forgotten_resource_keeps_running_so_it_is_no_saving() -> None:
    sides, changes = one(
        d.plan([d.change("aws_instance.a", "forget", {"instance_type": "m5.2xlarge"}, None)])
    )
    assert sides["after"]["aws_instance.a"].instance_type == "m5.2xlarge"
    assert [c.change for c in changes] == ["unchanged"]


def test_data_sources_and_deposed_objects_are_not_resources() -> None:
    data = d.change("aws_instance.d", "read", None, {"instance_type": "m5.2xlarge"})
    data["mode"] = "data"
    old = d.change("aws_instance.a", "delete", {"instance_type": "m5.large"}, None, deposed="ab12")
    now = d.change(
        "aws_instance.a", "no-op", {"instance_type": "m5.large"}, {"instance_type": "m5.large"}
    )
    sides, changes = one(d.plan([data, old, now]))
    assert [c.change for c in changes] == ["unchanged"] and list(sides["after"]) == [
        "aws_instance.a"
    ]


def test_drift_is_reported_by_resource() -> None:
    doc = scaled(6, 10) | {"resource_drift": [d.change(WEB, "update", d.asg(4), d.asg(6))]}
    assert planjson.changes(planjson.load(d.raw(doc))).drifted == {WEB}


# --- two plans ----


def test_two_plans_compare_their_end_states() -> None:
    def doc(n: int) -> dict:
        return d.plan(
            resources=[d.resource(WEB, d.asg(n)), d.resource("aws_launch_template.t", d.template())]
        )

    sides, changes = two(doc(6), doc(10))
    assert (sides["before"][WEB].count, sides["after"][WEB].count) == (6, 10)
    assert [c.change for c in changes] == ["changed"]


@pytest.mark.parametrize("actions", ["forget/create", "create/forget"])
def test_a_replacement_that_leaves_the_old_one_running_is_not_quantified(actions: str) -> None:
    old, new = {"instance_type": "m5.2xlarge"}, {"instance_type": "m5.large"}
    base = d.plan(resources=[d.resource("aws_instance.a", old)])
    changed = [d.change("aws_instance.a", actions, old, new)]
    head = d.plan(changed, [d.resource("aws_instance.a", new)])
    for sides in (one(head)[0], two(base, head)[0]):
        assert sides["after"]["aws_instance.a"].missing


def test_a_resource_the_head_plan_forgets_is_not_a_saving() -> None:
    v = {"instance_type": "m5.2xlarge"}
    base = d.plan(resources=[d.resource("aws_instance.a", v)])
    head = d.plan([d.change("aws_instance.a", "forget", v, None)])
    _, changes = two(base, head)
    assert [c.change for c in changes] == ["unchanged"]


# --- modules, count and for_each ----


@pytest.mark.parametrize("mode", ["one plan", "two plans"])
def test_resources_in_modules_are_read(mode: str) -> None:
    address, v = 'module.app["eu"].module.web.aws_instance.a', {"instance_type": "m5.2xlarge"}
    inner = {"resources": [d.config(address)]}
    module = {"app": {"module": {"module_calls": {"web": {"module": inner}}}}}
    head = d.plan([d.change(address, "create", None, v)], [d.resource(address, v)])
    head["configuration"]["root_module"]["module_calls"] = module
    sides, changes = one(head) if mode == "one plan" else two(d.plan(), head)
    unit = sides["after"][address]
    assert (unit.instance_type, unit.region) == ("m5.2xlarge", "eu-west-1")
    assert [(c.address, c.change) for c in changes] == [(address, "added")]


def test_equal_instances_are_one_row_with_their_count() -> None:
    v = {"instance_type": "m5.large"}
    res = [d.change(f"aws_instance.a[{i}]", "create", None, v) for i in range(3)]
    sides, changes = one(d.plan(res))
    assert sides["after"]["aws_instance.a"].count == 3
    assert [c.address for c in changes] == ["aws_instance.a"]


def test_different_for_each_instances_are_separate_rows() -> None:
    res = [
        d.change('aws_instance.a["s"]', "create", None, {"instance_type": "m5.large"}),
        d.change('aws_instance.a["l"]', "create", None, {"instance_type": "m5.2xlarge"}),
    ]
    sides, _ = one(d.plan(res))
    assert {a: u.instance_type for a, u in sides["after"].items()} == {
        'aws_instance.a["s"]': "m5.large",
        'aws_instance.a["l"]': "m5.2xlarge",
    }


def test_a_group_made_twice_counts_twice() -> None:
    res = [
        d.change(f"{WEB}[{i}]", "create", None, d.asg(3, name=f"web-{i}", arn=None))
        for i in range(2)
    ]
    template = d.change("aws_launch_template.t", "create", None, d.template())
    sides, _ = one(d.plan([*res, template], configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG]))
    assert sides["after"][WEB].count == 6


def test_same_name_in_two_modules_stays_apart() -> None:
    res = [
        d.change(f"module.{m}.aws_instance.a", "create", None, {"instance_type": t})
        for m, t in (("x", "m5.large"), ("y", "m5.2xlarge"))
    ]
    sides, _ = one(d.plan(res))
    assert sorted(sides["after"]) == ["module.x.aws_instance.a", "module.y.aws_instance.a"]


# --- what is not known is never filled in ----


@pytest.mark.parametrize(
    ("tf_type", "key"), [("aws_instance", "instance_type"), ("aws_db_instance", "instance_class")]
)
def test_an_unknown_type_is_missing_not_a_removal(tf_type: str, key: str) -> None:
    known = {"multi_az": False}
    res = d.change(f"{tf_type}.a", "update", known | {key: "m5.large"}, known)  # type: unknown
    sides, _ = one(d.plan([res]))
    assert sides["after"][f"{tf_type}.a"].missing == ("instance_type",)


def test_a_multi_az_database_runs_two_instances() -> None:
    v = {"instance_class": "db.r5.xlarge", "multi_az": True}
    sides, _ = one(d.plan([d.change("aws_db_instance.a", "create", None, v)]))
    unit = sides["after"]["aws_db_instance.a"]
    assert (unit.instance_type, unit.count, unit.missing) == ("db.r5.xlarge", 2, ())


@pytest.mark.parametrize(
    ("after", "written", "gap"),
    [
        ({"multi_az": False}, None, False),
        ({}, {}, False),  # not in the configuration: AWS makes one instance
        ({}, {"multi_az": d.refs("var.ha")}, True),  # known only after apply
        ({}, None, True),  # and nothing says which of the two it is
        ({"multi_az": None}, {}, True),  # sensitive
    ],
)
def test_multi_az_is_known_or_missing(after: dict, written: dict | None, gap: bool) -> None:
    v = {"instance_class": "db.r5.xlarge"} | after
    configs = [] if written is None else [d.config("aws_db_instance.a", written)]
    sides, _ = one(d.plan([d.change("aws_db_instance.a", "create", None, v)], configs=configs))
    assert bool(sides["after"]["aws_db_instance.a"].missing) is gap


@pytest.mark.parametrize(
    ("bounds", "count"),
    [({"min_size": 50}, 50), ({"max_size": 1}, 1), ({"min_size": 1, "max_size": 9}, 2)],
)
def test_a_group_runs_within_its_bounds(bounds: dict, count: int) -> None:
    """Real state fills in `desired_capacity`. AWS moves it when a new bound passes it."""
    template = d.change("aws_launch_template.t", "no-op", d.template(), d.template())
    sides, changes = one(d.plan([d.change(WEB, "update", d.asg(2), d.asg(2, **bounds)), template]))
    assert (sides["before"][WEB].count, sides["after"][WEB].count) == (2, count)
    assert changes[0].carbon_relevant is (count != 2)


def test_an_unknown_bound_is_missing() -> None:
    v = d.asg(2)
    del v["min_size"]
    sides, _ = one(d.plan([d.change(WEB, "create", None, v)]))
    assert "min_size" in sides["after"][WEB].missing


@pytest.mark.parametrize(
    ("tf_type", "before", "after"),
    [
        ("aws_db_instance", {"allocated_storage": 100}, {"allocated_storage": 20000}),
        ("aws_instance", {"root_block_device": [{"volume_size": 20}]}, {"root_block_device": []}),
    ],
)
def test_a_change_the_reader_has_no_figure_for_is_listed(tf_type, before, after) -> None:
    same = {"instance_type": "m5.large", "instance_class": "db.r5.xlarge", "multi_az": False}
    _, changes = one(d.plan([d.change(f"{tf_type}.a", "update", same | before, same | after)]))
    assert [(c.change, c.carbon_relevant) for c in changes] == [("changed", False)]


@pytest.mark.parametrize("bad", ["6", 2.5, -1, True, 1e400, 10**12, [6]])
def test_a_capacity_that_is_not_a_plain_count_is_missing(bad: object) -> None:
    raw = d.raw(scaled(6, 987)).replace(
        b"987", json.dumps(bad).replace("Infinity", "1e400").encode()
    )
    sides = planjson.changes(planjson.load(raw))
    sides = {"after": compare(view(sides.before), view(sides.after)).after}
    assert sides["after"][WEB].missing == ("desired_capacity",)


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"mixed_instances_policy": [{"x": 1}]}, "mixed instances policy"),
        ({"launch_configuration": "lc-1"}, "launch configuration"),
    ],
)
def test_other_ways_to_launch_are_named(extra: dict, reason: str) -> None:
    v = d.asg(6, launch_template=[], **extra)
    sides, _ = one(d.plan([d.change(WEB, "create", None, v)]))
    assert reason in sides["after"][WEB].missing


def test_a_change_to_something_unknown_on_both_sides_is_still_listed() -> None:
    def mixed(itype: str) -> dict:
        override = [{"instance_type": itype}, {"weighted_capacity": "2"}]
        policy = [{"launch_template": [{"override": override}]}]
        return d.asg(6, launch_template=[], mixed_instances_policy=policy)

    _, changes = one(d.plan([d.change(WEB, "update", mixed("m5.large"), mixed("m5.2xlarge"))]))
    assert [(c.address, c.change, c.carbon_relevant) for c in changes] == [(WEB, "changed", True)]


def test_a_launch_template_no_group_accounts_for_is_listed() -> None:
    """For example the one of a fleet, a type this check does not read."""
    res = d.change("aws_launch_template.t", "update", d.template(), d.template("m5.large", None))
    _, changes = one(d.plan([res]))
    assert [(c.address, c.change) for c in changes] == [("aws_launch_template.t", "changed")]


# --- which launch template, and which version of it ----


def _rolled(version: str | None, configs: list | None = None, **after: object) -> dict:
    """The template's type changes, so a new version is made; the group uses `version`."""
    doc = d.plan(
        [
            d.change(WEB, "update", d.asg(6), d.asg(6, version)),
            d.change(
                "aws_launch_template.t",
                "update",
                d.template(),
                d.template("m5.large", None, **after),
            ),
        ],
        configs=configs or [d.ASG_CONFIG, d.TEMPLATE_CONFIG],
    )
    return doc


@pytest.mark.parametrize("version", [None, "$Latest"], ids=["known after apply", "$Latest"])
def test_a_group_that_follows_the_template_gets_the_new_type(version: str | None) -> None:
    sides, changes = one(_rolled(version))
    assert sides["before"][WEB].instance_type == "m5.2xlarge"
    assert sides["after"][WEB].instance_type == "m5.large"
    assert [(c.address, c.carbon_relevant) for c in changes] == [(WEB, True)]


@pytest.mark.parametrize("version", ["3", "$Default", ""])
def test_a_group_pinned_to_an_old_version_does_not_get_the_new_type(version: str) -> None:
    sides, _ = one(_rolled(version))
    assert sides["after"][WEB].instance_type is None
    assert sides["after"][WEB].missing == ("launch template version",)


def test_default_follows_when_the_template_moves_its_default() -> None:
    sides, _ = one(_rolled("$Default", update_default_version=True))
    assert sides["after"][WEB].instance_type == "m5.large"


def test_the_template_is_found_by_id_not_by_the_configuration() -> None:
    """The configuration is the head's; the group before the change used another template."""
    other = d.template("m5.large", id="lt-0other", name="other")
    doc = d.plan(
        [
            d.change(
                WEB,
                "update",
                d.asg(6, launch_template=[{"id": "lt-0other", "version": "3"}]),
                d.asg(6),
            ),
            d.change("aws_launch_template.t", "no-op", d.template(), d.template()),
            d.change("aws_launch_template.old", "delete", other, None),
        ],
        configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
    )
    sides, _ = one(doc)
    assert sides["before"][WEB].instance_type == "m5.large"
    assert sides["after"][WEB].instance_type == "m5.2xlarge"


def _keyed(reference: dict, *types: tuple[str, str], groups: tuple[str, ...] = ("web",)) -> object:
    """A new group `web["web"]`, one of `groups`, that takes one of several templates."""
    new = {"name": "web", "arn": None}
    v = d.asg(10, launch_template=[{"version": "$Latest"}], **new)
    templates = [
        d.change(f'aws_launch_template.t["{k}"]', "create", None, {"instance_type": t})
        for k, t in types
    ]
    cfg = d.config(WEB, {"launch_template": [{"id": reference}]})
    made = [d.change(f'{WEB}["{k}"]', "create", None, v) for k in groups]
    sides, _ = one(d.plan([*made, *templates], configs=[cfg]))
    after = sides["after"]
    return after.get(WEB) or after[f'{WEB}["web"]']


TWO = (("web", "m5.large"), ("large", "m5.2xlarge"))


def test_a_template_chosen_by_key() -> None:
    t = "aws_launch_template.t"
    assert (
        _keyed(d.refs(f'{t}["large"].id', f'{t}["large"]', t), *TWO).instance_type == "m5.2xlarge"
    )
    both = _keyed(d.refs(t, "each.key"), *TWO, groups=("web", "large"))
    assert both.instance_type == "m5.large"
    same = (("web", "m5.large"), ("large", "m5.large"))
    assert _keyed(d.refs(t, "each.value.size", "each.value"), *same).instance_type == "m5.large"


@pytest.mark.parametrize(
    "index", [("each.value.size", "each.value"), ("local.size",), ("each.key", "var.x"), ()]
)
def test_a_template_chosen_by_something_else_is_missing(index: tuple) -> None:
    """The group's own key happens to be a template's key too. It is not the one it uses."""
    unit = _keyed(d.refs("aws_launch_template.t", *index), *TWO, groups=("web", "large"))
    assert unit.missing == ("instance_type",)


def test_a_template_chosen_by_text_made_from_the_key_is_missing() -> None:
    """`t["${each.key}-gpu"]` has the same references as `t[each.key]`. The keys tell them apart."""
    types = (("web", "m5.large"), ("web-gpu", "m5.24xlarge"))
    unit = _keyed(d.refs("aws_launch_template.t", "each.key"), *types)
    assert unit.missing == ("instance_type",)


def test_only_the_template_a_group_uses_is_left_out_of_the_list() -> None:
    def named(key: str, itype: str) -> dict:
        return d.template(itype, id=f"lt-0{key}")

    v = d.asg(6, launch_template=[{"id": "lt-0web", "version": "3"}])
    t = "aws_launch_template.t"
    res = [
        d.change(WEB, "no-op", v, v),
        d.change(f'{t}["web"]', "no-op", named("web", "m5.large"), named("web", "m5.large")),
        d.change(f'{t}["eks"]', "update", named("eks", "m5.large"), named("eks", "m5.2xlarge")),
    ]
    _, changes = one(d.plan(res))
    assert [(c.address, c.change) for c in changes if c.change != "unchanged"] == [(t, "changed")]


@pytest.mark.parametrize("version", ["$Default", "", "1"])
def test_the_first_version_is_right_for_a_new_group_only(version: str) -> None:
    """Planned from nothing, every template is new. Changing its type makes a second version, which
    a group on version 1 or on the default does not get."""

    def doc(itype: str, desired: int) -> dict:
        v = d.asg(desired, launch_template=[{"version": version}])
        res = [
            d.resource(WEB, v),
            d.resource("aws_launch_template.t", {"instance_type": itype, "name": "web"}),
        ]
        return d.plan(resources=res, configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG])

    sides, _ = two(d.plan(), doc("m5.large", 2))
    assert sides["after"][WEB].instance_type == "m5.large" and not sides["after"][WEB].missing
    sides, _ = two(doc("m5.large", 2), doc("m5.large", 4))
    assert not sides["after"][WEB].missing
    sides, _ = two(doc("m5.large", 2), doc("m5.2xlarge", 2))
    assert sides["after"][WEB].missing == ("launch template version",)


# --- templates a group reaches through locals, variables and outputs ----

T, G = "aws_launch_template.t", "aws_autoscaling_group.web"
HIDDEN = d.config(G)  # a `dynamic` block, which a plan does not show
LOCAL = d.config(G, {"launch_template": [{"id": d.refs("local.template_id")}]})
NEW = d.asg(3, launch_template=[{}], name="web", arn=None)


def _called(name: str, configs: list[dict], source: str = "./m", **more: object) -> dict:
    """One module call; `more` has its arguments, `outputs` and `calls`."""
    inner = {"resources": configs} | {
        k: more.pop(k) for k in ("outputs", "module_calls") if k in more
    }
    return {name: {"source": source, "expressions": more, "module": inner}}


def _through(resources: dict[str, str | None], root: list[dict], calls: dict) -> object:
    """The unit of the one group; `resources` are new templates by address, with their types."""
    group = next(a for a in resources if "autoscaling_group" in a)
    made = [
        d.change(a, "create", None, NEW if t is None else {"instance_type": t})
        for a, t in resources.items()
    ]
    doc = d.plan(made, configs=root)
    doc["configuration"]["root_module"]["module_calls"] = calls
    return one(doc)[0]["after"][group]


@pytest.mark.parametrize("group", [HIDDEN, LOCAL])
def test_a_module_that_hides_its_reference_uses_the_template_it_makes(group: dict) -> None:
    """How terraform-aws-modules/autoscaling is written."""
    made = {
        f"module.a.{G}": None,
        f"module.a.{T}": "m5.large",
        f"module.b.{T}": "m5.4xlarge",
        T: "c5.large",
    }
    unit = _through(
        made, [d.config(T)], _called("a", [group, d.config(T)]) | _called("b", [d.config(T)])
    )
    assert unit.instance_type == "m5.large" and not unit.missing


def test_two_different_templates_it_could_use_are_missing() -> None:
    made = {
        f"module.a.{G}": None,
        f"module.a.{T}": "m5.large",
        "module.a.aws_launch_template.u": "m5.xlarge",
    }
    unit = _through(made, [], _called("a", [HIDDEN, d.config(T)]))
    assert unit.instance_type is None and unit.missing == ("instance_type",)


def test_a_template_given_to_the_module() -> None:
    made = {f"module.a.{G}": None, T: "m5.large", "aws_launch_template.other": "m5.xlarge"}
    given = d.refs(f"{T}.id", T)
    calls = _called("a", [HIDDEN], launch_template_id=given)
    assert _through(made, [d.config(T)], calls).instance_type == "m5.large"
    written = d.config(G, {"launch_template": [{"id": d.refs("var.lt")}]})
    assert (
        _through(made, [d.config(T)], _called("a", [written], lt=given)).instance_type == "m5.large"
    )
    # an argument that says nothing about a template is no reason to take one
    unit = _through(made, [d.config(T)], _called("a", [HIDDEN], label=d.refs("local.name")))
    assert unit.missing == ("instance_type",)


def test_a_template_from_another_modules_output() -> None:
    made = {f"module.a.{G}": None, f"module.lt.{T}": "m5.large", T: "m5.xlarge"}
    out = {"id": {"expression": d.refs(f"{T}.id", T)}}
    calls = _called("lt", [d.config(T)], outputs=out) | _called(
        "a", [HIDDEN], launch_template_id=d.refs("module.lt.id", "module.lt")
    )
    assert _through(made, [d.config(T)], calls).instance_type == "m5.large"


def test_a_module_inside_the_one_that_has_the_output() -> None:
    made = {
        f"module.g.{G}": None,
        f'module.a["x"].{T}': "m5.large",
        'module.a["x"].module.b["y"].aws_iam_role.r': "",
    }
    out = {"id": {"expression": d.refs(f"{T}.id", T)}}
    inner = _called("b", [d.config("aws_iam_role.r")])
    calls = _called("a", [d.config(T)], outputs=out, module_calls=inner) | _called(
        "g", [HIDDEN], launch_template_id=d.refs('module.a["x"].id', 'module.a["x"]', "module.a")
    )
    assert _through(made, [], calls).instance_type == "m5.large"


def test_a_template_that_may_already_exist_is_missing() -> None:
    """The module looks one up. Which of the two it uses is not in the plan."""
    data = d.config(T) | {"mode": "data"}
    made = {f"module.a.{G}": None, "module.a.aws_launch_template.n": "m5.large"}
    calls = _called("a", [HIDDEN, d.config("aws_launch_template.n"), data])
    assert _through(made, [], calls).missing == ("instance_type",)


@pytest.mark.parametrize(
    "leads_to",
    [
        ("aws_ssm_parameter.p.value", "aws_ssm_parameter.p"),
        ("data.aws_ssm_parameter.p.value", "data.aws_ssm_parameter.p"),
        ("module.lookup.id", "module.lookup"),  # a module that makes nothing
        ("module.lookup.gone", "module.lookup"),
        ("module.lookup",),
        ("each.value.id", "each.value"),
    ],
)
def test_a_template_from_something_that_cannot_be_followed_is_missing(leads_to: tuple) -> None:
    """The module makes a template too. It is not said that the group uses that one."""
    made = {f"module.a.{G}": None, f"module.a.{T}": "m5.large"}
    data = d.config("aws_launch_template.x") | {"mode": "data"}
    out = {"id": {"expression": d.refs("data.aws_launch_template.x.id")}}
    calls = _called("lookup", [data], outputs=out)
    given = _called("a", [HIDDEN, d.config(T)], launch_template_id=d.refs(*leads_to))
    assert _through(made, [], calls | given).missing == ("instance_type",)
    direct = d.config(G, {"launch_template": [{"id": d.refs(*leads_to)}]})
    inside = _called("a", [direct, d.config(T)], module_calls=calls)
    assert _through(made, [], inside).missing == ("instance_type",)


@pytest.mark.parametrize("over", ["var.groups", "module.lt.all"])
def test_a_template_in_what_for_each_goes_over(over: str) -> None:
    """How terraform-aws-modules/eks is written: one object holds everything about a group. The
    template in it is one the group may use, and its other parts say nothing about templates."""
    made = {f'module.a["x"].{G}': None, f'module.a["x"].{T}': "m5.large"}
    given = _called(
        "a", [HIDDEN, d.config(T)], launch_template_id=d.refs("each.value.id", "each.value")
    )
    given["a"]["for_each_expression"] = d.refs(over)

    def unit(*parts: str, templates: dict) -> object:
        out = {"all": {"expression": d.refs(*parts)}}
        calls = _called("lt", [d.config(T)], outputs=out) if over != "var.groups" else {}
        outer = _called("m", [d.config(T)], module_calls=given | calls, groups=d.refs(*parts))
        names = {f"module.m.{a}": t for a, t in made.items()} | templates
        return _through(names, [d.config(T)], outer)

    place = T if over == "var.groups" else f"module.m.module.lt.{T}"
    assert unit(f"{T}.id", T, templates={place: "m5.24xlarge"}).missing == ("instance_type",)
    assert unit(f"{T}.id", T, templates={place: "m5.large"}).instance_type == "m5.large"
    if over == "var.groups":
        assert unit("aws_iam_policy.p.arn", templates={}).instance_type == "m5.large"


@pytest.mark.parametrize(
    ("kind", "own", "template"),
    [
        ("aws_instance", "instance_type", {"launch_template": [{"version": "1"}]}),
        (
            "aws_eks_node_group",
            "instance_types",
            {"launch_template": [{"version": "1"}], "scaling_config": [{"desired_size": 3}]},
        ),
    ],
)
def test_a_server_on_the_first_version_does_not_get_a_second(
    kind: str, own: str, template: dict
) -> None:
    address = f"{kind}.a"
    config = d.config(address, {"launch_template": [{"id": d.refs(f"{T}.id", T)}]})

    def doc(itype: str, **more: object) -> dict:
        made = [d.resource(address, template | more), d.resource(T, {"instance_type": itype})]
        return d.plan(resources=made, configs=[config, d.config(T)])

    sides, _ = two(doc("m5.large"), doc("m5.24xlarge"))
    assert sides["after"][address].missing == ("launch template version",)
    sides, _ = two(doc("m5.large"), doc("m5.large"))
    assert not sides["after"][address].missing


@pytest.mark.parametrize(
    ("written", "missing"),
    [
        (d.refs("var.type"), ()),  # nobody gave the module one
        (d.refs("aws_ssm_parameter.t.value"), ("instance_type",)),
        (d.refs("local.type"), ("instance_type",)),
    ],
)
def test_an_own_type_that_is_not_known_is_missing(written: dict, missing: tuple) -> None:
    """A plan leaves out a type that was not given and one that is only known later."""
    server = "aws_instance.a"
    block = [{"id": d.refs(f"{T}.id", T)}]
    configs = [d.config(server, {"launch_template": block, "instance_type": written}), d.config(T)]
    made = [
        d.change(server, "create", None, {"launch_template": [{}]}),
        d.change(T, "create", None, {"instance_type": "m5.large"}),
    ]
    assert one(d.plan(made, configs=configs))[0]["after"][server].missing == missing


def test_references_that_go_in_a_circle_end() -> None:
    made = {f"module.a.{G}": None, T: "m5.large"}
    out = {"x": {"expression": d.refs("var.template")}}
    calls = _called("a", [HIDDEN], outputs=out, template=d.refs("module.a.x", "module.a"))
    assert _through(made, [d.config(T)], calls).missing == ("instance_type",)


def test_one_of_two_groups_exists() -> None:
    """`a ? group.one.name : group.two.name`: a module makes one of the two."""
    schedule = d.config(
        "aws_autoscaling_schedule.s",
        {"autoscaling_group_name": d.refs("aws_autoscaling_group.two.name", f"{G}.name")},
    )
    v = {"recurrence": "0 8 * * MON-FRI", "time_zone": "UTC", "min_size": 3, "max_size": 3}
    off = {"recurrence": "0 20 * * MON-FRI", "min_size": 0, "max_size": 0, "desired_capacity": 0}
    s = "aws_autoscaling_schedule.s"
    changes = [
        d.change(G, "create", None, {k: x for k, x in d.asg(3).items() if k != "name"}),
        d.change(T, "no-op", d.template(), d.template()),
        d.change(f'{s}["on"]', "create", None, v | {"desired_capacity": 3}),
        d.change(f'{s}["off"]', "create", None, v | off),
    ]
    sides, _ = one(d.plan(changes, configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG, schedule]))
    unit = sides["after"][G]
    assert not unit.missing and unit.hours_per_year < 8760


def test_a_data_source_does_not_hide_the_resource_beside_it() -> None:
    """`data.aws_launch_template.t` and `aws_launch_template.t` are two things."""
    made = {G: None, T: "m5.large"}
    data = d.config(T) | {"mode": "data"}
    assert _through(made, [d.ASG_CONFIG, d.TEMPLATE_CONFIG, data], {}).instance_type == "m5.large"


def test_a_template_outside_the_plan_is_missing() -> None:
    sides, _ = one(d.plan([d.change(WEB, "create", None, d.asg(6))]))
    assert sides["after"][WEB].missing == ("instance_type",)


# --- region ----


def _region(values: dict, region: dict | None, extra: list | None = None, **top: object) -> object:
    res = d.change("aws_instance.a", "create", None, {"instance_type": "m5.large"} | values)
    cfg = [d.config(a["address"]) for a in [res, *(extra or [])]]
    sides, _ = one(d.plan([res, *(extra or [])], configs=cfg, region=region, **top))
    return sides["after"]["aws_instance.a"].region


VAR = d.refs("var.region")


def test_region_sources() -> None:
    arn = d.arn("ec2", "eu-west-2", "instance/i-1")
    assert _region({"region": "eu-west-3", "arn": arn}, d.REGION) == "eu-west-3"
    assert _region({"arn": arn}, d.REGION) == "eu-west-2"
    assert _region({}, d.REGION) == "eu-west-1"
    assert _region({"availability_zone": "eu-west-2b"}, None) == "eu-west-2"
    # the provider decides where a resource goes; a zone that disagrees is only a mistake in the PR
    assert _region({"availability_zone": "eu-west-2b"}, d.REGION) == "eu-west-1"


@pytest.mark.parametrize("value", ["prod", "unknown", "", "eu-west-1a", "EU-WEST-1"])
def test_a_value_that_is_not_a_region_is_unknown(value: str) -> None:
    assert _region({}, {"constant_value": value}) is None


def test_a_variable_does_not_give_the_region() -> None:
    """`var.x == "eu-west-1" ? "eu-west-2" : "eu-west-1"` has the same reference as `var.x`."""
    assert _region({}, VAR, variables={"region": {"value": "eu-west-1"}}) is None


def _sibling(name: str, region: str) -> dict:
    v = {"instance_type": "m5.large", "arn": d.arn("ec2", region, "instance/i-2")}
    return d.change(f"aws_instance.{name}", "no-op", v, v)


def test_the_provider_region_can_come_from_its_other_resources() -> None:
    local = d.refs("local.region")
    assert _region({}, local) is None
    assert _region({}, local, [_sibling("b", "eu-west-2")]) == "eu-west-2"
    assert _region({}, local, [_sibling("b", "eu-west-2"), _sibling("c", "eu-west-1")]) is None
    # one provider block for several regions (OpenTofu's provider for_each): nothing to infer
    assert _region({}, d.refs("each.value"), [_sibling("b", "eu-west-2")]) is None


def test_an_alias_without_a_region_does_not_take_the_default_providers() -> None:
    v = {"instance_type": "m5.large"}
    doc = d.plan(
        [d.change("aws_instance.a", "create", None, v)],
        configs=[d.config("aws_instance.a", provider="aws.us")],
    )
    sides, _ = one(doc)
    assert sides["after"]["aws_instance.a"].region is None


# --- schedules ----


def _schedules(
    *sizes: tuple[str, object],
    desired: int = 0,
    name: object = "web",
    group: dict | None = None,
    extra: tuple[dict, ...] = ({}, {}),
) -> dict:
    v = d.asg(desired, **(group or {}))
    res = [
        d.change(WEB, "no-op", v, v),
        d.change("aws_launch_template.t", "no-op", d.template(), d.template()),
    ]
    cfg = [d.ASG_CONFIG, d.TEMPLATE_CONFIG]
    for i, (cron, size) in enumerate(sizes):
        s = {"recurrence": cron, "time_zone": "UTC", "desired_capacity": size}
        s |= {"min_size": 0, "max_size": 10} | (extra[i] if i < len(extra) else {})
        if name is not None:
            s["autoscaling_group_name"] = name
        address = f"aws_autoscaling_schedule.s{i}"
        res.append(d.change(address, "create", None, s))
        cfg.append(d.config(address, {"autoscaling_group_name": d.refs(f"{WEB}.name", WEB)}))
    return d.plan(res, configs=cfg)


ON, OFF = ("0 8 * * 1-5", 4), ("0 20 * * 1-5", 0)


@pytest.mark.parametrize("name", ["web", None], ids=["by name", "by reference"])
def test_a_schedule_sets_hours_and_the_scheduled_size(name: object) -> None:
    """Real state read at night says 0 instances. The schedule says 4 of them on weekdays."""
    sides, _ = one(_schedules(ON, OFF, name=name))
    unit = sides["after"][WEB]
    assert unit.count == 4 and unit.hours_per_year == pytest.approx(60 * 8760 / 168)
    assert not unit.missing


@pytest.mark.parametrize(
    "sizes",
    [
        (ON, ("0 20 * * 1-5", None)),
        (ON, ("@daily", 0)),
        (ON, ("0 8 * * 1-5", 2)),  # two sizes at one time
        (ON, ("0 20 1 * *", 0)),
        (("0 8 * 12 *", 4), OFF),
        (("", 4),),  # once, and nothing ever changes it back
    ],
)
def test_a_schedule_without_a_known_week_is_missing(sizes: tuple) -> None:
    sides, _ = one(_schedules(*sizes))
    assert sides["after"][WEB].missing == ("schedule",)


@pytest.mark.parametrize(
    ("sizes", "count", "weekly_hours"),
    [
        ((ON, OFF, ("0 18 * * 1-5", 2)), 4, 5 * (10 + 1)),
        ((ON, OFF, ("0 12 * * 1-5", 0)), 4, 5 * 4),
        ((ON, ("0 18 * * 1-5", 2)), 4, 5 * 10 + (168 - 50) / 2),
        ((ON,), 4, 168),
        ((OFF,), 0, 168),
        ((ON, OFF, ("", 9)), 4, 5 * 12),  # once a year is not part of the week
    ],
)
def test_a_schedule_with_other_times(sizes: tuple, count: int, weekly_hours: float) -> None:
    unit = one(_schedules(*sizes))[0]["after"][WEB]
    assert (unit.count, unit.missing) == (count, ())
    assert unit.hours_per_year == pytest.approx(weekly_hours * 8760 / 168)


KEEP = {"min_size": -1, "max_size": -1}


@pytest.mark.parametrize(
    ("group", "extra"),
    [
        ({}, (KEEP, KEEP)),  # the group's own bounds, 0 and 1000
        ({"min_size": 9}, ({}, {})),  # the actions replace the group's bounds
        ({}, ({"min_size": 4, "max_size": 4}, {"min_size": 0, "max_size": 0})),
        ({}, ({"end_time": ""}, {"end_time": None})),
    ],
)
def test_a_scheduled_size_within_its_bounds_is_known(group: dict, extra: tuple) -> None:
    sides, _ = one(_schedules(ON, OFF, group=group, extra=extra))
    assert (sides["after"][WEB].count, sides["after"][WEB].missing) == (4, ())


@pytest.mark.parametrize(
    ("group", "extra"),
    [
        ({"min_size": 2}, (KEEP, KEEP)),  # it cannot go down to 0
        ({"max_size": 3}, (KEEP, KEEP)),  # nor up to 4
        ({"min_size": None}, (KEEP, KEEP)),
        ({}, (KEEP, {})),  # what holds after one action was set by the other
        ({}, ({"max_size": 3}, {})),
        ({}, ({"min_size": None}, {})),
        ({}, ({"end_time": "2026-01-31T00:00:00Z"}, {})),
    ],
)
def test_a_scheduled_size_that_does_not_hold_is_missing(group: dict, extra: tuple) -> None:
    sides, _ = one(_schedules(ON, OFF, group=group, extra=extra))
    assert "schedule" in sides["after"][WEB].missing


def test_an_end_time_known_only_after_apply_is_missing() -> None:
    doc = _schedules(ON, OFF)
    for r in doc["configuration"]["root_module"]["resources"]:
        if r["type"] == "aws_autoscaling_schedule":
            r["expressions"]["end_time"] = d.refs("var.until")
    sides, _ = one(doc)
    assert sides["after"][WEB].missing == ("schedule",)


def test_a_known_standby_does_not_hide_a_change_but_an_unknown_one_may() -> None:
    v = {"instance_class": "db.r5.xlarge", "multi_az": True, "port": 1}
    _, changes = one(d.plan([d.change("aws_db_instance.a", "update", v, v | {"port": 2})]))
    assert [(c.change, c.carbon_relevant) for c in changes] == [("changed", False)]
    _, changes = one(d.plan([d.change("aws_db_instance.a", "update", v, v | {"multi_az": None})]))
    assert [(c.change, c.carbon_relevant) for c in changes] == [("changed", True)]


def test_a_schedule_whose_group_is_not_known_may_be_for_any_group() -> None:
    """`module.asg.id` or `local.name`: the group's own name is known, the schedule's is not."""
    doc = _schedules(ON, OFF, name=None)
    for r in doc["configuration"]["root_module"]["resources"]:
        if r["type"] == "aws_autoscaling_schedule":
            r["expressions"]["autoscaling_group_name"] = d.refs("module.asg.id", "module.asg")
    sides, _ = one(doc)
    assert sides["after"][WEB].missing == ("schedule",)


def test_a_new_tag_on_a_group_with_a_gap_is_no_reason_to_fail() -> None:
    v = d.asg(2, mixed_instances_policy=[{"x": 1}])
    tagged = v | {"tag": [{"key": "Owner", "value": "web", "propagate_at_launch": True}]}
    _, changes = one(d.plan([d.change(WEB, "update", v, tagged)]))
    assert [(c.change, c.carbon_relevant) for c in changes] == [("changed", False)]
    _, changes = one(d.plan([d.change(WEB, "update", v, tagged | {"max_size": 9})]))
    assert [(c.change, c.carbon_relevant) for c in changes] == [("changed", True)]


def test_a_schedule_for_an_unknown_group_marks_the_groups_it_may_be_for() -> None:
    doc = _schedules(ON, OFF, name=None)
    doc["configuration"]["root_module"]["resources"] = [d.ASG_CONFIG, d.TEMPLATE_CONFIG]
    del doc["resource_changes"][0]["change"]["after"]["name"]  # known after apply
    sides, _ = one(doc)
    assert sides["after"][WEB].missing == ("schedule",)


# --- real plans ----


def test_a_plan_written_by_terraform() -> None:
    """Terraform 1.9.8, from trivy-checks (THIRD_PARTY.md). We never run Terraform (ADR-0021)."""
    doc = planjson.load((FIXTURES / "terraform-1.9.8-trivy-checks.json").read_bytes())
    sides = planjson.changes(doc)
    c = compare(view(sides.before), view(sides.after))
    unit = c.after["aws_autoscaling_group.this"]
    # It asks for 20 instances with a maximum of 1, so 1 is all that could ever run.
    assert (unit.instance_type, unit.count, unit.region) == ("t2.micro", 1, "us-west-1")
    assert not unit.missing
    assert c.after == compare(view(sides.before), view(planjson.planned(doc))).after


# --- guardrails on suggestions (invariant 6): every instance, and no tag nobody can read ----


def tag(key: str, value: str) -> dict:
    return {"key": key, "value": value, "propagate_at_launch": True}


FULL = [tag("Environment", "dev"), tag("Owner", "x")]


def guarded(tmp_path: Path, *tags: list | None, **change: object) -> tuple[list, list, list]:
    """(allowed, blocked, suppressed) for a new group with one instance per entry of `tags`."""
    from types import SimpleNamespace

    from emissiongate.config import load_settings
    from emissiongate.contracts import Resource
    from emissiongate.core.policy import Policy
    from emissiongate.orchestrator.gate import Gate

    made = []
    for n, t in enumerate(tags):
        values = d.asg(3, name=f"web-{n}", arn=None, tag=t)
        if t is None:
            del values["tag"]
        made.append(d.change(f'{WEB}["{n}"]', "create", None, values, **change))
    template = d.change("aws_launch_template.t", "create", None, d.template())
    sides, _ = one(d.plan([*made, template], configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG]))
    unit = sides["after"][WEB] if len(tags) > 1 else sides["after"][f'{WEB}["0"]']
    s = load_settings(tmp_path, ci=True)
    ctx = SimpleNamespace(policy=Policy.from_docs(s.policy(), s.suppressions()))
    r = Resource(resource_id="web", kind="ec2_asg", region="eu-west-1", tags=unit.tags)
    own = [(u.tags, u.unclear_tags) for u in unit.instances or (unit,)]
    return Gate(s, tmp_path, "b", "h")._guardrails(ctx, r, own)  # type: ignore[arg-type]


@pytest.mark.parametrize("order", [1, -1])
def test_one_protected_instance_protects_the_block_they_share(tmp_path: Path, order: int) -> None:
    both = [FULL, [*FULL, tag("Role", "DR")]][::order]
    assert guarded(tmp_path, *both)[:2] == ([], ["tag:Role=DR"])
    allowed, blocked, _ = guarded(tmp_path, FULL, FULL)
    assert "schedule" in allowed and blocked == []


@pytest.mark.parametrize(
    "hidden",
    [
        [*FULL, {"key": "Role"}],  # the value is known only after apply
        [*FULL, {"value": "DR"}],
        [*FULL, None],
        None,  # all of them
    ],
)
def test_a_tag_the_plan_does_not_say_refuses(tmp_path: Path, hidden: list | None) -> None:
    allowed, blocked, _ = guarded(tmp_path, FULL, hidden)
    assert allowed == [] and "unknown-tag:Role" in blocked


def test_a_sensitive_tag_refuses(tmp_path: Path) -> None:
    mask = {"tag": [{}, {}, {"value": True}]}
    tags = [*FULL, tag("Role", "DR")]
    allowed, blocked, _ = guarded(tmp_path, tags, tags, after_sensitive=mask)
    assert allowed == [] and blocked == ["unknown-tag:Role"]


def test_many_limited_resources_make_one_short_note() -> None:
    from emissiongate.orchestrator.gate import _limited_note

    note = _limited_note([(f"module.m{'x' * 90}.{n}", ["missing-tag:Owner"]) for n in range(500)])
    assert note.startswith("policy limits the suggestions for 500 resources (missing-tag:Owner)")
    assert len(note) < 700


def test_a_template_that_two_groups_share_is_not_edited() -> None:
    """`rightsize` and `graviton` change the launch template, so they would change both groups."""
    from emissiongate.orchestrator.gate import _own_template

    def fleet(template: str, *groups: str) -> dict:
        def block(g: str) -> dict:
            ref = d.refs(f"aws_launch_template.{template}.id", f"aws_launch_template.{template}")
            return d.config(g, {"launch_template": [{"id": ref}]})

        made = [d.change(g, "create", None, d.asg(3, version=None, arn=None)) for g in groups]
        lt = f"aws_launch_template.{template}"
        made.append(d.change(lt, "create", None, d.template()))
        return one(d.plan(made, configs=[*map(block, groups), d.config(lt)]))[0]["after"]

    alone, both = fleet("web", WEB), fleet("web", WEB, f"{WEB}_dr")
    other = fleet("shared", WEB)
    assert all(u.instance_type for units in (alone, both, other) for u in units.values())
    template = 'resource "aws_launch_template" "web" {}\n'
    group = (
        'resource "aws_autoscaling_group" "web" {\n'
        "  launch_template {\n    id = aws_launch_template.web.id\n"
        "    version = aws_launch_template.web.latest_version\n  }\n}\n"
    )
    code = {"main.tf": template + group, "modules/m/main.tf": "x = aws_launch_template.web.id\n"}
    assert _own_template(alone[WEB], alone, code)
    assert not _own_template(both[WEB], both, code)
    assert not _own_template(other[WEB], other, code)
    fleet = (
        'resource "aws_ec2_fleet" "dr" {\n  launch_template_config {\n'
        "    launch_template_specification {\n      launch_template_name = REF\n"
        '      version = "1"\n    }\n  }\n}\n'
    )
    node = 'resource "aws_eks_node_group" "dr" {\n  launch_template {\n    id = REF\n  }\n}\n'
    # uses that the plan does not resolve
    mixed = group.replace('"web" {', '"web_dr" {')
    for extra in (
        {"dr.tf": mixed},
        {"dr.tf": 'module "dr" {\n  template = aws_launch_template.web.id\n}\n'},
        {"dr.tf": 'locals {\n  t = "${aws_launch_template.web.id}"\n}\n'},
        {"dr.tf.json": '{"locals": {"t": "${aws_launch_template.web.id}"}}'},
        {"dr.tf": "x = aws_launch_template.web.id\ny = (\n"},
        {"dr.tf": None},
        {"dr.tf": "locals {\n  t = resource.aws_launch_template.web.id\n}\n"},
        {"dr.tf": "locals {\n  t = (aws_launch_template\n  .web.id)\n}\n"},
        {"dr.tf": "locals {\n  t = aws_launch_template\n}\n"},
        # named without a reference, or through something that hides which one it is
        {"dr.tf": fleet.replace("REF", '"web"')},
        {"dr.tf": fleet.replace("REF", "var.template")},
        {"dr.tf": fleet.replace("REF", 'var.x ? "web" : aws_launch_template.b.name')},
        {"dr.tf": fleet.replace("REF", "data.aws_launch_template.b.name")},
        {"dr.tf": node.replace("REF", '"lt-0a1b2c3d"')},
        {
            "dr.tf": node.replace(
                "launch_template {", 'dynamic "launch_template" {\n  content {'
            ).replace("REF", '"lt-0a1b2c3d"')
            + "}\n"
        },
        {"dr.tf.json": '{"resource": {"aws_x": {"i": {"launch_template": {"id": "lt-1"}}}}}'},
    ):
        assert not _own_template(alone[WEB], alone, code | extra), extra
    named = code | {"main.tf": group + 'resource "aws_launch_template" "web" {\n  name = "w"\n}\n'}
    module = 'module "dr" {\n  template = REF\n}\n'
    for extra, own in (('"w"', False), ('["lt-0a1b"]', False), ('"x"', True)):
        files = named | {"dr.tf": module.replace("REF", extra)}
        assert bool(_own_template(alone[WEB], alone, files)) is own, extra
    computed = {k: v.replace('name = "w"', 'name = "web-${var.env}"') for k, v in named.items()}
    for extra, own in (('"web-${var.env}"', False), ('"db-${var.env}"', True)):
        files = computed | {"dr.tf": "\n" + module.replace("REF", extra)}
        assert bool(_own_template(alone[WEB], alone, files)) is own, extra
    others = {"b.tf": group.replace("web", "web_b"), "c.tf": "# my.aws_launch_template.web\n"}
    assert _own_template(alone[WEB], alone, code | others)
    others["d.tf"] = fleet.replace("REF", "aws_launch_template.b.name")
    others["e.tf"] = node.replace("REF", "aws_launch_template.b[0].id")
    assert _own_template(alone[WEB], alone, code | others)
    # a group in another module, whose template the plan does not show
    unknown = replace(alone[WEB], group="x", module="module.m", parts=())
    assert not _own_template(alone[WEB], alone | {"dr": unknown}, code)
