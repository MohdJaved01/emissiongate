"""The sweep's inventory: a plan says what runs, the metrics how much, the code where (ADR-0067)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import plandocs as d
import pytest
from conftest import EstatePaths, make_context

from emissiongate.agents import collector
from emissiongate.core import planjson
from emissiongate.core.factors import Factors
from emissiongate.core.interventions import footprint

HOURS = 35 * 24
WEB, TEMPLATE, DB = "aws_autoscaling_group.web", "aws_launch_template.t", "aws_db_instance.web"
CODE = """resource "aws_launch_template" "t" {
  instance_type = "m5.2xlarge"
}
resource "aws_autoscaling_group" "web" {
  launch_template {
    id = aws_launch_template.t.id
  }
}
"""
BUCKET = 'resource "aws_s3_bucket" "logs" {\n  bucket = "synthetic-logs"\n}\n'
AS_OF = "2026-10-01T00:00:00Z"
STORED = {"running": None, "cpu": None, "stored_gb": {"STANDARD": 5000.0}, "as_of": AS_OF}


def _metrics(folder: Path, name: str, **changes: object) -> None:
    series = {
        "synthetic": False,
        "resource_id": name,
        "start": "2026-08-31T00:00:00Z",
        "hours": HOURS,
        "running": [6] * HOURS,
        "cpu": [0.1] * HOURS,
        "gpu": None,
        "requests": None,
    }
    (folder / "metrics").mkdir(exist_ok=True)
    text = json.dumps(series | changes)
    (folder / "metrics" / f"{name}.json").write_text(text, encoding="utf-8")


Collect = Callable[..., tuple[dict, dict]]


@pytest.fixture
def collect(tmp_path: Path, estate: EstatePaths, factors: Factors) -> Collect:
    def run(
        *resources: dict,
        configs: list[dict] | None = None,
        code: str = CODE,
        after: planjson.Side | None = None,
        now: datetime = datetime(2026, 10, 5, tzinfo=UTC),
    ) -> tuple[dict, dict]:
        (tmp_path / "main.tf").write_text(code, encoding="utf-8")
        ctx = replace(
            make_context(tmp_path, estate, factors),
            data_dir=tmp_path,
            estate_dir=tmp_path,
            origin="customer",
            now=now,
        )
        doc = d.plan(
            resources=list(resources), configs=configs or [d.ASG_CONFIG, d.TEMPLATE_CONFIG]
        )
        facts, skipped = collector.collect(ctx, planjson.planned(doc), after)
        return {f.resource.resource_id: f for f in facts}, dict(skipped)

    return run


def _group(**extra: object) -> list[dict]:
    return [d.resource(WEB, d.asg(**extra)), d.resource(TEMPLATE, d.template())]


def test_the_plan_says_what_and_the_metrics_how_much(tmp_path: Path, collect: Collect) -> None:
    """6 of 6 instances in half of the hours and 2 in the others: 4 on average, 35,040 hours a
    year. The size in the plan, 9, is that of one moment."""
    _metrics(tmp_path, "web", running=[6, 2] * (HOURS // 2))
    facts, skipped = collect(*_group(desired=9))
    web = facts["web"]
    assert skipped == {}
    assert (web.resource.instance_type, web.resource.region) == ("m5.2xlarge", "eu-west-1")
    assert (web.resource.count, web.instance_hours_yr) == (6, 35_040.0)
    assert web.resource.tags == {"Owner": "data"}
    assert (web.resource.tf_file, web.resource.tf_address) == ("main.tf", WEB)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        (None, "no metrics series"),
        ({"synthetic": True}, "its metrics say they are synthetic, and this run is of customer"),
        ({"start": "2026-06-01T00:00:00Z"}, "its metrics end on 2026-07-06"),
        ({"cpu": [2.0] * HOURS}, "its metrics cannot be used"),
        ({"running": None, "cpu": None}, "how many instances ran"),
    ],
)
def test_metrics_that_do_not_fit_give_no_figure(
    tmp_path: Path, collect: Collect, changes: dict | None, why: str
) -> None:
    if changes is not None:
        _metrics(tmp_path, "web", **changes)
    facts, skipped = collect(*_group())
    assert facts == {} and why in skipped[WEB]


def test_a_module_and_a_name_used_twice_are_listed(tmp_path: Path, collect: Collect) -> None:
    """The metrics have the name of a resource. Two with one name could be given each other's."""
    _metrics(tmp_path, "web")
    values = {"instance_class": "db.r5.large", "multi_az": False}
    twice = CODE + 'resource "aws_db_instance" "web" {\n}\n'
    configs = [d.ASG_CONFIG, d.TEMPLATE_CONFIG, d.config(DB)]
    facts, skipped = collect(*_group(), d.resource(DB, values), configs=configs, code=twice)
    assert facts == {}
    assert "more than one resource has the name web" in skipped[WEB]
    assert "more than one resource has the name web" in skipped[DB]
    inside = d.resource(f"module.a.{DB}", values)
    facts, skipped = collect(*_group(), inside)
    assert list(facts) == ["web"]
    assert "it is in a module" in skipped[f"module.a.{DB}"]


def test_a_resource_without_code_gets_no_figure(tmp_path: Path, collect: Collect) -> None:
    _metrics(tmp_path, "web")
    facts, skipped = collect(*_group(), code="# nothing\n")
    assert facts == {} and "where it is written" in skipped[WEB]


def test_a_change_that_was_not_applied_stops_the_proposal(tmp_path: Path, collect: Collect) -> None:
    """The code says m5.large and m5.2xlarge runs: a fix of the code would be of another size."""
    _metrics(tmp_path, "web")
    after = d.plan(
        resources=[d.resource(WEB, d.asg()), d.resource(TEMPLATE, d.template("m5.large"))],
        configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
    )
    facts, skipped = collect(*_group(), after=planjson.planned(after))
    assert facts == {} and "a change was not applied" in skipped[WEB]


@pytest.mark.parametrize(
    ("values", "others", "lifecycle"),
    [
        ({}, [], False),
        ({"lifecycle_rule": [{"enabled": True}]}, [], True),
        ({}, [{"bucket": "synthetic-logs"}], True),
        ({}, [{"bucket": "another"}], False),
        ({}, [{}], True),  # the plan does not say of which bucket it is
    ],
)
def test_a_bucket_with_rules_of_its_own_is_known(
    tmp_path: Path, collect: Collect, values: dict, others: list[dict], lifecycle: bool
) -> None:
    _metrics(tmp_path, "logs", **STORED)
    rules = "aws_s3_bucket_lifecycle_configuration.x"
    found = [d.resource("aws_s3_bucket.logs", {"bucket": "synthetic-logs", "tags": {}} | values)]
    found += [d.resource(rules, o) for o in others]
    configs = [d.config("aws_s3_bucket.logs"), d.config(rules)]
    facts, skipped = collect(*found, configs=configs, code=BUCKET)
    assert skipped == {}
    logs = facts["logs"]
    assert (logs.resource.storage_tb, logs.resource.storage_class) == (5.0, "STANDARD")
    assert logs.meta["lifecycle"] is lifecycle


def test_a_bucket_with_several_classes_has_no_figure(tmp_path: Path, collect: Collect) -> None:
    _metrics(tmp_path, "logs", **STORED | {"stored_gb": {"STANDARD": 1.0, "STANDARD_IA": 1.0}})
    bucket = d.resource("aws_s3_bucket.logs", {"bucket": "synthetic-logs"})
    _, skipped = collect(bucket, configs=[d.config("aws_s3_bucket.logs")], code=BUCKET)
    assert skipped == {"aws_s3_bucket.logs": "it has several classes"}


# --- what the reviews of the first version found --------------------------------------------


def _database(tags: dict | None = None, **extra: object) -> dict:
    given = {"instance_class": "db.r5.4xlarge", "multi_az": False, "tags": tags, "tags_all": tags}
    return d.resource("aws_db_instance.db", given | extra)


DB_CODE = 'resource "aws_db_instance" "db" {\n  instance_class = "db.r5.4xlarge"\n}\n'
DB_CONFIG = [d.config("aws_db_instance.db")]


def test_a_standby_is_counted_as_the_gate_counts_it(
    tmp_path: Path, collect: Collect, factors: Factors
) -> None:
    """METHODOLOGY §3d: the series counts a Multi-AZ database once. 2 x 138.794 kg = 277.588."""
    _metrics(tmp_path, "db", running=[1] * HOURS, cpu=[0.05] * HOURS)
    kg = {}
    for multi in (False, True):
        facts, skipped = collect(_database(multi_az=multi), configs=DB_CONFIG, code=DB_CODE)
        assert skipped == {}
        kg[multi] = footprint(facts["db"], factors).kg_co2e_yr
        assert facts["db"].resource.count == 1 + multi
    assert kg[True] == pytest.approx(2 * kg[False])


def test_a_protection_that_is_not_applied_yet_protects(tmp_path: Path, collect: Collect) -> None:
    """The figure stays, and every set of tags is asked: also the ones that only the code has."""
    _metrics(tmp_path, "db", running=[1] * HOURS)
    own = {"Environment": "prod", "Owner": "data"}
    after = d.plan(resources=[_database(own | {"Role": "DR"})], configs=DB_CONFIG)
    facts, skipped = collect(
        _database(own), configs=DB_CONFIG, code=DB_CODE, after=planjson.planned(after)
    )
    assert skipped == {}
    assert [tags.get("Role") for tags, _ in facts["db"].tag_sets] == [None, "DR"]


def test_the_size_is_that_of_the_same_hours_as_the_load(tmp_path: Path, collect: Collect) -> None:
    long_ago = [40] + [2] * (2 * HOURS - 1)
    start = "2026-07-27T00:00:00Z"
    _metrics(tmp_path, "web", running=long_ago, cpu=[0.1] * 2 * HOURS, start=start)
    facts, _ = collect(*_group())
    assert (facts["web"].resource.count, facts["web"].instance_hours_yr) == (2, 17_520.0)


def test_other_kinds_are_listed_and_their_names_count(tmp_path: Path, collect: Collect) -> None:
    """`web.json` could be the load of either, and nothing disappears without a word."""
    _metrics(tmp_path, "web")
    cache = "aws_elasticache_cluster.Web"
    values = {"node_type": "cache.r5.large", "num_cache_nodes": 1}
    configs = [d.ASG_CONFIG, d.TEMPLATE_CONFIG, d.config(cache)]
    facts, skipped = collect(*_group(), d.resource(cache, values), configs=configs)
    assert facts == {}
    assert "does not read this kind" in skipped[cache]
    assert "more than one resource has the name web" in skipped[WEB]


def test_metrics_say_whose_they_are_and_when(tmp_path: Path, collect: Collect) -> None:
    _metrics(tmp_path, "web", resource_id="another")
    assert "of another resource" in collect(*_group())[1][WEB]
    _metrics(tmp_path, "web", start="2027-01-01T00:00:00Z")
    assert "start in the future" in collect(*_group())[1][WEB]
    bucket = d.resource("aws_s3_bucket.logs", {"bucket": "synthetic-logs"})
    for as_of, why in ((None, "need as_of"), ("2021-01-01T00:00:00Z", "end on 2021-01-01")):
        _metrics(tmp_path, "logs", **STORED | {"as_of": as_of})
        _, skipped = collect(bucket, configs=[d.config("aws_s3_bucket.logs")], code=BUCKET)
        assert why in skipped["aws_s3_bucket.logs"]
