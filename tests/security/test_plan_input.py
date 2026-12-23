"""A plan file is an input like any other (THREAT_MODEL B3.7, B3.8, ADR-0031): bounded, strict, and
full of secrets that must not leave it."""

from __future__ import annotations

import json

import plandocs as d
import pytest

from emissiongate.agents.diff_collector import compare, view
from emissiongate.core import planjson
from emissiongate.core.planjson import PlanError

SECRET = "hunter2-secret"


def refused(raw: bytes) -> str:
    with pytest.raises(PlanError) as exc:
        planjson.changes(planjson.load(raw))
    assert SECRET not in str(exc.value)
    assert exc.value.__suppress_context__ or exc.value.__context__ is None
    return str(exc.value)


def test_a_plan_over_the_size_limit_is_refused(monkeypatch) -> None:
    raw = d.raw(d.plan([]))
    monkeypatch.setattr(planjson, "MAX_BYTES", len(raw))
    planjson.load(raw)
    with pytest.raises(PlanError, match="larger than"):
        planjson.load(raw + b" ")


@pytest.mark.parametrize("version", ["0.2", "2.0", "1", "1.x", "", None, 1.2, "1.2\n", SECRET])
def test_other_format_versions_are_refused(version: object) -> None:
    assert "format_version" in refused(d.raw(d.plan([], format_version=version)))


@pytest.mark.parametrize("version", ["1.0", "1.1", "1.2", "1.9", "1.12"])
def test_every_1_x_format_is_read(version: str) -> None:
    planjson.changes(planjson.load(d.raw(d.plan([], format_version=version))))


@pytest.mark.parametrize(
    ("raw", "hint"),
    [
        (b"", "JSON"),
        (b"[]", "object"),
        (b"PK\x03\x04binary", "show -json"),
        (b'{"@level":"info"}\n{"@level":"info"}', "show -json"),
        ('{"format_version":"1.2"}'.encode("utf-16"), "UTF-16"),
        (b'{"a": "\xff"}', "UTF-8"),
        (b'{"a": NaN}', "JSON"),
        (b'{"format_version": "1.2", "format_version": "1.2"}', "twice"),
        (b"[" * 200_000, "JSON"),
        (f'{{"{SECRET}": '.encode(), "JSON"),
    ],
    ids=range(10),
)
def test_anything_else_is_refused_with_a_hint(raw: bytes, hint: str) -> None:
    assert hint in refused(raw)


@pytest.mark.parametrize(
    "extra",
    [{"errored": True}, {"complete": False}, {"deferred_changes": [{"reason": "x"}]}],
    ids=["errored", "incomplete", "deferred"],
)
def test_a_plan_that_does_not_cover_everything_is_refused(extra: dict) -> None:
    refused(d.raw(d.plan([], **extra)))


def test_a_state_file_is_not_a_plan() -> None:
    """`show -json` of a state has a format_version too. As a plan it would say "no changes"."""
    state = {"format_version": "1.0", "terraform_version": "1.10.6", "values": {"root_module": {}}}
    refused(d.raw(state))
    with pytest.raises(PlanError):
        planjson.planned(planjson.load(d.raw(state)))


def test_a_plan_without_its_changes_is_refused() -> None:
    doc = d.plan(resources=[d.resource("aws_instance.a", {"instance_type": "m5.large"})])
    assert "resource_changes" in refused(d.raw(doc))


V = {"instance_type": "m5.large"}


@pytest.mark.parametrize(
    "entry",
    [
        5,
        d.change("aws_instance.a", "teleport", V, V),
        d.change("aws_instance.a", "create", None, None),
        d.change("aws_instance.a", "delete", None, None),
        d.change("aws_instance.a", "update", V, None),
        d.change("aws_instance.a", "create", None, "x"),
        d.change("aws_instance.a", "create", None, V) | {"mode": None},
        d.change("aws_instance.a", "create", None, V) | {"address": "aws_instance.b"},
        d.change("aws_instance.a", "create", None, V) | {"module_address": "module.m"},
        d.change("aws_instance.a", "create", None, V) | {"address": 7},
        d.change("aws_instance.a", "create", None, V) | {"change": None},
    ],
)
def test_a_malformed_change_refuses_the_plan(entry: object) -> None:
    refused(json.dumps(d.plan([]) | {"resource_changes": [entry]}).encode())


def test_an_address_listed_twice_refuses_the_plan() -> None:
    c = d.change("aws_instance.a", "create", None, V)
    refused(d.raw(d.plan([c, c])))


def test_a_sensitive_value_is_never_used() -> None:
    after = {"instance_type": SECRET, "tags": {"Owner": SECRET}, "region": "eu-west-1"}
    mask = {"instance_type": True, "tags": {"Owner": True}}
    doc = d.plan([d.change("aws_instance.a", "create", None, after, after_sensitive=mask)])
    unit = view(planjson.changes(planjson.load(d.raw(doc))).after)
    (only,) = compare(view(planjson.changes(planjson.load(d.raw(doc))).before), unit).after.values()
    assert only.instance_type is None and only.missing == ("instance_type",)
    assert SECRET not in repr(only)


def test_a_sensitive_value_is_never_used_from_planned_values() -> None:
    res = d.resource("aws_instance.a", {"instance_type": SECRET}) | {"sensitive_values": True}
    side = planjson.planned(planjson.load(d.raw(d.plan(resources=[res]))))
    assert SECRET not in repr(side) and SECRET not in repr(view(side))


def test_nothing_from_the_plan_is_in_a_repr() -> None:
    """A traceback or a log line that shows one of these objects must not show a secret."""
    values = V | {"user_data": SECRET}
    doc = d.plan([d.change("aws_instance.a", "create", None, values)])
    sides = planjson.changes(planjson.load(d.raw(doc)))
    assert SECRET not in repr(sides) and SECRET not in repr(view(sides.after))
