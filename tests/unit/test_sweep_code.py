"""What a sweep reads from an estate's code, and what a fix must show in its plan (ADR-0040)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import plandocs as d
import pytest

from emissiongate.agents.collector import scan_terraform
from emissiongate.agents.diff_collector import UNCLEAR, PlanView, Unit
from emissiongate.agents.validator import _edits_only_it, _guarded, _has_effect, validate
from emissiongate.config import load_settings
from emissiongate.contracts import PatchDecision, Resource
from emissiongate.core.policy import Policy
from emissiongate.orchestrator.budget import BudgetExceeded

GROUP = 'resource "aws_autoscaling_group" "%s" {\n  launch_template {\n    id = %s\n  }\n}\n'
TEMPLATE = 'resource "aws_launch_template" "web" {\n  instance_type = "m5.large"\n}\n'
OWN = GROUP % ("web", "aws_launch_template.web.id")
SCHEDULE = 'resource "aws_autoscaling_schedule" "s" {\n  autoscaling_group_name = %s\n  %s\n}\n'
OFF = 'recurrence = "0 20 * * *"\n  desired_capacity = 0'


def estate(tmp_path: Path, **files: str) -> Path:
    for name, text in files.items():
        (tmp_path / name.replace("__", ".")).write_text(text, encoding="utf-8")
    return tmp_path


def test_a_schedule_belongs_to_the_group_it_names(tmp_path: Path) -> None:
    code = estate(
        tmp_path,
        a__tf=OWN + GROUP % ("db", "x"),
        b__tf=SCHEDULE % ("aws_autoscaling_group.web.name", OFF),
    )
    refs = scan_terraform(code)
    assert refs["web"].schedules == {"time_zone": "", "down": "0 20 * * *"}
    assert refs["db"].schedules == {}


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("b__tf", SCHEDULE % ('"web"', OFF)),
        ("b__tf", SCHEDULE % ("aws_autoscaling_group.web[0].name", OFF)),
        ("b__tf", SCHEDULE % ("local.group", OFF)),
        ("b__tf", SCHEDULE % ("aws_autoscaling_group.web.name", OFF) + "resource {"),  # not read
        ("b__tf__json", '{"resource": {"aws_autoscaling_schedule": {"s": {}}}}'),
        ("b__tofu", SCHEDULE % ('"web"', OFF)),
    ],
)
def test_a_schedule_that_may_be_of_any_group_stops_the_proposal(
    tmp_path: Path, name: str, text: str
) -> None:
    """A group with any schedule entry gets no `schedule` fix (`core/interventions.py`)."""
    refs = scan_terraform(estate(tmp_path, a__tf=OWN, **{name: text}))
    assert refs["web"].schedules


JSON_OVERRIDE = '{"resource": {"aws_launch_template": {"web": {"image_id": "ami-0synthetic"}}}}'


def web() -> Resource:
    return Resource(
        resource_id="web",
        kind="ec2_asg",
        region="eu-west-1",
        tags={},
        tf_file="a.tf",
        tf_address="aws_autoscaling_group.web",
    )


@pytest.mark.parametrize(
    ("files", "alone"),
    [
        ({"a__tf": OWN + TEMPLATE}, True),
        ({"a__tf": OWN, "b__tf": TEMPLATE}, False),  # the fix edits the file of the group
        ({"a__tf": OWN + TEMPLATE, "b__tf": GROUP % ("api", "aws_launch_template.web.id")}, False),
        ({"a__tf": OWN + TEMPLATE, "b__tofu": "resource {"}, False),
        ({"a__tf": OWN + TEMPLATE, "b_override__tf": TEMPLATE}, False),
        ({"a__tf": OWN + TEMPLATE, "b__tf__json": JSON_OVERRIDE}, False),
    ],
)
def test_a_template_is_edited_only_for_its_one_group(
    tmp_path: Path, files: dict[str, str], alone: bool
) -> None:
    why = _edits_only_it(estate(tmp_path, **files), web(), "graviton")
    assert (why is None) == alone, why
    assert _edits_only_it(tmp_path, web(), "schedule") is None  # it leaves the template alone


def planned(size: str, other: str = "m5.large", more: tuple = (), **extra: dict) -> dict:
    found, configs = list(more), []
    for name, kind in (("web", size), ("api", other)):
        t, g = f"aws_launch_template.{name}", f"aws_autoscaling_group.{name}"
        block = [{"id": f"lt-{name}"}]
        found += [
            d.resource(t, d.template(kind, id=f"lt-{name}", name=name)),
            d.resource(g, d.asg(2, name=name, launch_template=block)),
        ]
        refs = {"launch_template": [{"id": d.refs(f"{t}.id", t)}]}
        configs += [d.config(t), d.config(g, refs)]
    return d.plan(resources=found, configs=configs, **extra)


@pytest.mark.parametrize(
    ("after", "shown"),
    [
        (planned("m7g.large"), True),
        (planned("m5.large"), False),  # something overrides the edit
        (planned("m7g.xlarge"), False),  # not the size of the decision
        (planned("m7g.large", "m7g.large"), False),  # another group changed too
        (None, False),
        ({"format_version": "99.0"}, False),
    ],
)
def test_a_fix_must_show_its_effect_in_the_plan(after: dict | None, shown: bool) -> None:
    decision = PatchDecision(
        candidate_id="web:graviton",
        template="graviton",
        params={"target_instance_type": "m7g.large"},
        rationale="test",
    )
    assert _has_effect(planned("m5.large"), after, web(), decision) is shown


def test_the_effect_shows_also_where_the_region_is_a_variable() -> None:
    region = d.refs("var.region")
    before, after = (planned(size, region=region) for size in ("m5.large", "m7g.large"))
    decision = PatchDecision(
        candidate_id="web:rightsize",
        template="rightsize",
        params={"target_instance_type": "m7g.large"},
        rationale="test",
    )
    assert _has_effect(before, after, web(), decision)


BILLED = {"Environment": "staging", "Owner": "web"}  # what the bill says of the group


def with_template(
    unknown: dict | None = None, defaults: bool = False, group: dict | None = None, **given: object
) -> dict:
    """The plan of the group `web`, whose launch template has these arguments."""
    t, g = "aws_launch_template.web", "aws_autoscaling_group.web"
    refs = {"launch_template": [{"id": d.refs(f"{t}.id", t)}]}
    values = d.template("m5.large") | {"tags": None, "tag_specifications": []} | given
    made = d.change(t, "create", None, values)
    made["change"]["after_unknown"] = unknown or {}
    plan = d.plan(
        [made],
        resources=[d.resource(t, values), d.resource(g, d.asg(2) | (group or {}))],
        configs=[d.config(t), d.config(g, refs)],
    )
    if defaults:
        for provider in plan["configuration"]["provider_config"].values():
            provider["expressions"]["default_tags"] = [{"tags": d.refs("var.tags")}]
    return plan


def guarded(tmp_path: Path, plan: dict | None, template: str, *suppressed: dict) -> str | None:
    s = load_settings(tmp_path, ci=True)
    policy = Policy.from_docs(s.policy(), s.suppressions() | {"suppressions": list(suppressed)})
    ctx = SimpleNamespace(policy=policy, today=date(2026, 12, 24))
    group = web().model_copy(update={"tags": BILLED})
    return _guarded(ctx, group, template, plan)[0]  # type: ignore[arg-type]


PROTECTED = {"Criticality": "prod-critical"}


@pytest.mark.parametrize("template", ["graviton", "rightsize", "schedule", "time_shift"])
@pytest.mark.parametrize(
    "plan",
    [
        with_template(tags=PROTECTED),
        with_template(tags={}, tags_all=PROTECTED),  # the provider's default_tags
        with_template(tag_specifications=[{"resource_type": "instance", "tags": {"Role": "DR"}}]),
        with_template({"tags": {"Role": True}}, tags={"Name": "x"}),  # known after apply
        with_template({"tags_all": True}, defaults=True),
        with_template(
            {"tag_specifications": [{"tags": {"Role": True}}]}, tag_specifications=[{"tags": {}}]
        ),
        None,
    ],
)
def test_a_protected_template_protects_its_group(
    tmp_path: Path, plan: dict | None, template: str
) -> None:
    assert guarded(tmp_path, plan, template)


def mixed(*types: str, spec: list | None = None) -> dict:
    """The arguments of a group whose policy lists the types; the template says all the rest."""
    named = [{"launch_template_id": "lt-0synthetic", "launch_template_name": "web"}]
    listed = [
        {"instance_type": t, "weighted_capacity": "", "launch_template_specification": spec or []}
        for t in types
    ]
    block = [{"launch_template_specification": named, "override": listed}]
    return {"launch_template": [], "mixed_instances_policy": [{"launch_template": block}]}


@pytest.mark.parametrize("template", ["graviton", "schedule", "time_shift"])
@pytest.mark.parametrize(
    "group",
    [
        mixed("m5.4xlarge"),
        mixed("m5.large", "m5a.large"),
        {"launch_template": [{"id": "lt-0synthetic", "version": "9"}]},  # not the newest version
    ],
)
def test_a_template_protects_also_where_its_type_is_not_used(
    tmp_path: Path, group: dict, template: str
) -> None:
    given = {"tags": PROTECTED}
    assert "Criticality" in (guarded(tmp_path, with_template(group=group, **given), template) or "")
    assert guarded(tmp_path, with_template(group=group), template) is None


@pytest.mark.parametrize(
    "group",
    [
        mixed("m5.large", spec=[{"launch_template_id": "lt-other"}]),
        {"launch_template": [{"id": "lt-other", "version": "$Latest"}]},  # not of this code
        {"tag": [{"key": "Criticality", "value": "prod-critical"}]},  # not on the bill yet
        {"tag": [{"key": "Criticality", "value": None}]},
    ],
)
def test_an_unknown_template_or_a_new_tag_protects(tmp_path: Path, group: dict) -> None:
    assert guarded(tmp_path, with_template(group=group), "schedule")


def test_a_group_has_one_of_three_arguments(tmp_path: Path) -> None:
    """The AWS provider's plan of a new group says nothing about a policy that is not written."""
    plan = with_template()
    (group,) = [r for r in resources_of(plan) if r["type"] == "aws_autoscaling_group"]
    del group["values"]["mixed_instances_policy"]
    assert guarded(tmp_path, plan, "schedule") is None
    group["values"]["launch_template"] = []
    assert guarded(tmp_path, plan, "schedule")
    group["values"]["launch_configuration"] = "web"  # it has no tags
    assert guarded(tmp_path, plan, "time_shift") is None


def resources_of(plan: dict) -> list[dict]:
    return plan["planned_values"]["root_module"]["resources"]


def test_other_tags_of_a_template_change_nothing(tmp_path: Path) -> None:
    # As the AWS provider plans it: without any tags, `tags_all` is always known after apply only.
    plans = [
        with_template({"tags_all": True}),
        with_template({"tags": {"Name": True}}, tags={"Team": "x"}),
    ]
    for template in ("graviton", "rightsize", "schedule"):
        assert [guarded(tmp_path, p, template) for p in plans] == [None, None]
    production = with_template(tags={"Environment": "production"})
    assert "without schedules" in (guarded(tmp_path, production, "schedule") or "")


def test_a_template_is_suppressed_by_its_name(tmp_path: Path) -> None:
    no = {"resource_id": "aws_launch_template.web", "intervention": "graviton"}
    no |= {"owner": "web-team", "reason": "x", "until": "2027-01-01", "label": "eg/wrong-fix"}
    assert "eg/wrong-fix:graviton" in (guarded(tmp_path, with_template(), "graviton", no) or "")
    assert guarded(tmp_path, with_template(), "schedule", no) is None


def fix(template: str, **params: str) -> PatchDecision:
    return PatchDecision(
        candidate_id=f"web:{template}", template=template, params=params, rationale="test"
    )


def action(name: str, size: int, cron: str) -> dict:
    return d.resource(
        f"aws_autoscaling_schedule.{name}",
        {
            "autoscaling_group_name": "web",
            "recurrence": cron,
            "time_zone": "Etc/UTC",
            "min_size": size,
            "max_size": size,
            "desired_capacity": size,
            "end_time": None,
        },
    )


ON, OFF_AT, LATER = "0 7 * * 1-5", "0 19 * * 1-5", "0 9 * * 1-5"
PAIR = (action("web_up", 2, ON), action("web_down", 0, OFF_AT))
MOVED = (action("web_up", 2, LATER), action("web_down", 0, "0 21 * * 1-5"))
NEW = (action("web_on", 2, ON), action("web_off", 0, OFF_AT))


@pytest.mark.parametrize(
    ("before", "after", "shown"),
    [
        ((), NEW, True),
        ((), (), False),
        ((), (action("web_on", 2, LATER), NEW[1]), False),  # other hours than decided
        (PAIR, NEW, False),  # there is one already, in a module for example
    ],
)
def test_a_schedule_must_show_its_hours(before: tuple, after: tuple, shown: bool) -> None:
    d_ = fix("schedule", on_cron=ON, off_cron=OFF_AT, time_zone="Etc/UTC", min_on="2")
    plans = planned("m5.large", more=before), planned("m5.large", more=after)
    assert _has_effect(*plans, web(), d_) is shown


@pytest.mark.parametrize(
    ("after", "shown"),
    [
        (MOVED, True),
        (PAIR, False),  # an override file gives the old times again
        ((MOVED[0], PAIR[1]), False),
        ((*MOVED, action("other", 1, ON)), False),
    ],
)
def test_a_moved_schedule_must_show_its_times(after: tuple, shown: bool) -> None:
    plans = planned("m5.large", more=PAIR), planned("m5.large", more=after)
    assert _has_effect(*plans, web(), fix("time_shift", start_cron=LATER)) is shown


def lifecycle(days: int = 30, expiration: list | None = None, name: str = "logs") -> dict:
    move = [{"days": days, "storage_class": "STANDARD_IA"}]
    rule = {"id": "emissiongate-tier", "transition": move, "expiration": expiration or []}
    return d.resource(f"aws_s3_bucket_lifecycle_configuration.{name}", {"rule": [rule]})


@pytest.mark.parametrize(
    ("before", "after", "shown"),
    [
        ((), (lifecycle(),), True),
        ((), (), False),
        ((), (lifecycle(days=60),), False),
        ((), (lifecycle(expiration=[{"days": 90}]),), False),
        ((), (lifecycle(), lifecycle(name="other")), False),
        ((lifecycle(),), (lifecycle(),), False),
    ],
)
def test_a_storage_tier_must_show_its_rule(before: tuple, after: tuple, shown: bool) -> None:
    bucket = Resource(
        resource_id="logs", kind="s3", region="eu-west-1", tags={}, tf_address="aws_s3_bucket.logs"
    )
    decision = fix("storage_tier", transition_days="30", storage_class="STANDARD_IA")
    plans = d.plan(resources=list(before)), d.plan(resources=list(after))
    assert _has_effect(*plans, bucket, decision) is shown


@pytest.mark.parametrize("left", [0, 1])
def test_no_plan_is_made_after_the_ceiling(tmp_path: Path, left: int) -> None:
    """Invariant 9: before the plan of the code as it is, and again before each attempt."""
    done: list[str] = []

    class Budget:
        checks = 0

        def check(self) -> None:
            self.checks += 1
            if self.checks > left:
                raise BudgetExceeded("max_run_seconds", 2, 1)

    class Space:
        history: tuple = ()

        def baseline(self) -> tuple:
            done.append("baseline")
            return None, with_template()

        def check_json(self, files: dict, attempt: int) -> tuple:
            raise AssertionError("no attempt may start")

    s = load_settings(tmp_path, ci=True)
    ctx = SimpleNamespace(
        estate_dir=estate(tmp_path, a__tf=OWN + TEMPLATE),
        policy=Policy.from_docs(s.policy(), s.suppressions()),
        today=date(2026, 12, 24),
        budget=Budget(),
        inject=(),
    )
    facts = SimpleNamespace(resource=web().model_copy(update={"tags": BILLED}))
    candidate = SimpleNamespace(candidate_id="web:schedule", intervention="schedule")
    decision = fix("schedule", on_cron=ON, off_cron=OFF_AT, time_zone="Etc/UTC", min_on="2")
    with pytest.raises(BudgetExceeded):
        validate(ctx, Space(), facts, candidate, decision, (), None, 3)  # type: ignore[arg-type]
    assert done == ["baseline"] * left


def many(different: bool) -> tuple[PlanView, Unit]:
    """A group and its launch template, each with 300 instances: 27 million sets of tags."""
    t = "aws_launch_template.web"
    sets = [({"Name": str(n)} if different else {}, frozenset()) for n in range(300)]
    one = Unit("g", "aws_autoscaling_group", "web", "eu-west-1", "g", templates=(t,))
    units = tuple(replace(one, tags=tags) for tags, _ in sets)
    return PlanView({}, {}, template_tags={t: sets}), replace(one, instances=units)


def test_a_large_count_does_not_stall_the_guardrails() -> None:
    view, unit = many(different=False)
    assert view.tags_of(unit) == [({}, frozenset())] * 2  # alone, and with the template's
    view, unit = many(different=True)
    assert view.tags_of(unit) == [UNCLEAR]  # refused, as whatever is not known


# --- the code must be that of the plan (ADR-0067) --------------------------------------------


def _database_code(**values: object) -> dict:
    given = {"instance_class": "db.r5.2xlarge", "multi_az": False, "tags": {}, "tags_all": {}}
    address = "aws_db_instance.db"
    return d.plan(resources=[d.resource(address, given | values)], configs=[d.config(address)])


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ({}, None),
        ({"instance_class": "db.r5.large"}, "the type in the code is not the one in the plan"),
        ({"tags": {"Environment": "staging"}}, "of the environment staging, and the plan of prod"),
        ({"tags": {"Role": "DR"}}, "protect it"),
        ({"tags": None, "tags_all": {"Criticality": "prod-critical"}}, "protect it"),
    ],
)
def test_the_code_of_a_database_is_asked_too(tmp_path: Path, code: dict, why: str | None) -> None:
    s = load_settings(tmp_path, ci=True)
    policy = Policy.from_docs(s.policy(), s.suppressions())
    ctx = SimpleNamespace(policy=policy, today=date(2026, 12, 24))
    db = Resource(
        resource_id="db",
        kind="rds",
        region="eu-west-1",
        instance_type="db.r5.2xlarge",
        tags={"Environment": "prod", "Owner": "data"},
        tf_file="main.tf",
        tf_address="aws_db_instance.db",
    )
    found = _guarded(ctx, db, "rightsize", _database_code(**code))[0]  # type: ignore[arg-type]
    assert found is None if why is None else why in (found or "")
