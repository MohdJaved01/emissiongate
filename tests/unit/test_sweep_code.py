"""What a sweep reads from an estate's code, and what a fix must show in its plan (ADR-0040)."""

from __future__ import annotations

from pathlib import Path

import plandocs as d
import pytest

from emissiongate.agents.collector import scan_terraform
from emissiongate.agents.validator import _edits_only_it, _has_effect
from emissiongate.contracts import PatchDecision, Resource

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


def planned(size: str, other: str = "m5.large", **extra: dict) -> dict:
    found, configs = [], []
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
