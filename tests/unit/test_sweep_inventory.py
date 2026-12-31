"""The sweep's inventory: a plan says what runs, the metrics how much, the code where (ADR-0067)."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import plandocs as d
import pytest
from conftest import EstatePaths, make_context

from emissiongate.agents import collector
from emissiongate.core import planjson, telemetry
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
        with closing(ctx.ledger):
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


def _by_address(folder: Path, address: str, **changes: object) -> None:
    name = telemetry.file_name(address)
    assert name
    _metrics(folder, name, **{"resource_id": address} | changes)


def test_a_name_used_twice_needs_metrics_by_address(tmp_path: Path, collect: Collect) -> None:
    """`web.json` could be of either, so it is not used. A file by address is of one of them, and
    then there is a figure, but no fix: its branch would have the name of both."""
    _metrics(tmp_path, "web")
    values = {"instance_class": "db.r5.large", "multi_az": False}
    twice = CODE + 'resource "aws_db_instance" "web" {\n}\n'
    configs = [d.ASG_CONFIG, d.TEMPLATE_CONFIG, d.config(DB)]
    facts, skipped = collect(*_group(), d.resource(DB, values), configs=configs, code=twice)
    assert facts == {}
    assert "more than one resource has the name web" in skipped[WEB]
    assert "more than one resource has the name web" in skipped[DB]
    _by_address(tmp_path, DB)
    facts, skipped = collect(*_group(), d.resource(DB, values), configs=configs, code=twice)
    assert list(facts) == [DB] and list(skipped) == [WEB]
    assert "more than one resource has the name web" in facts[DB].meta["no_fix"]


def test_what_is_in_a_module_gets_a_figure_and_no_fix(tmp_path: Path, collect: Collect) -> None:
    _metrics(tmp_path, "web")
    address = f'module.a["x"].{DB}'
    values = {"instance_class": "db.r5.large", "multi_az": True, "availability_zone": "eu-west-1a"}
    inside = d.resource(address, values)
    facts, skipped = collect(*_group(), inside)
    assert list(facts) == ["web"]
    assert "module.a%5B%22x%22%5D.aws_db_instance.web.json" in skipped[address]
    _by_address(tmp_path, address, running=[1] * HOURS)
    facts, skipped = collect(*_group(), inside)
    assert set(facts) == {"web", address} and skipped == {}
    db = facts[address]
    assert (db.resource.count, db.instance_hours_yr) == (2, 17_520.0)  # with its standby
    assert (db.resource.tf_file, db.resource.tf_address) == (None, address)
    assert "in a module" in db.meta["no_fix"] and "no_fix" not in facts["web"].meta
    assert db.meta["schedules"] == {"unsure": True}


def test_instances_that_differ_each_have_metrics(tmp_path: Path, collect: Collect) -> None:
    names = [f"aws_instance.w[{n}]" for n in range(2)]
    found = [
        d.resource(a, {"instance_type": t, "availability_zone": "eu-west-1a"})
        for a, t in zip(names, ("m5.large", "m5.xlarge"), strict=True)
    ]
    _by_address(tmp_path, names[1], running=[1] * HOURS)
    code = 'resource "aws_instance" "w" {\n}\n'
    facts, skipped = collect(*found, configs=[d.config("aws_instance.w")], code=code)
    assert list(facts) == [names[1]] and list(skipped) == [names[0]]
    assert "its instances differ" in facts[names[1]].meta["no_fix"]


def test_a_resource_without_code_gets_no_fix(tmp_path: Path, collect: Collect) -> None:
    _metrics(tmp_path, "web")
    facts, skipped = collect(*_group(), code="# nothing\n")
    assert skipped == {} and "where it is written" in facts[WEB].meta["no_fix"]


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
    assert facts["web"].meta["since"] == datetime(2026, 8, 31, tzinfo=UTC)  # the last 35 days


def test_a_year_is_made_of_whole_weeks(tmp_path: Path, collect: Collect) -> None:
    """Three weeks and two days: 100 hours at work in each week, and the two days are at work too.
    By hand: 100 / 168 of 8760 hours is 5214.286, and not (300 + 48) / 552 of them."""
    running = [1] * 48 + ([1] * 100 + [0] * 68) * 3
    start = "2026-09-10T00:00:00Z"
    _metrics(tmp_path, "web", running=running, cpu=[0.1] * 552, hours=552, start=start)
    facts, _ = collect(*_group())
    assert facts["web"].instance_hours_yr == pytest.approx(5214.286, abs=0.001)
    assert facts["web"].meta["since"] == datetime(2026, 9, 10, tzinfo=UTC)


def test_a_few_hours_give_no_figure(tmp_path: Path, collect: Collect, factors: Factors) -> None:
    """Also if none ran in them: three hours of nothing do not make a year of it."""
    for running in ([0] * 499, [2] * 499):
        _metrics(tmp_path, "web", running=running, cpu=[0.1] * 499, start="2026-09-10T00:00:00Z")
        facts, _ = collect(*_group())
        with pytest.raises(ValueError, match="499 hourly datapoints"):
            footprint(facts["web"], factors)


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
