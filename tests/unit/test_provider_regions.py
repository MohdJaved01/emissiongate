"""A provider's region that is a variable: only if the code says exactly that (GATE §3)."""

from __future__ import annotations

import plandocs as d
import pytest

from emissiongate.core import locate, planjson

VALUES = {"region": {"value": "eu-west-1"}, "other": {"value": "us-east-1"}, "n": {"value": 3}}


def found(*files: str, root: str = "", name: str = "main.tf", **more: str | None) -> dict:
    config = planjson.Config.of(d.plan([], variables=VALUES))
    tree = {f"{root}/{n}{name}".lstrip("/"): text for n, text in enumerate(files)}
    return locate.regions(tree | more, config, root)


def aws(region: str, alias: str = "") -> str:
    extra = f'  alias = "{alias}"\n' if alias else ""
    return f'provider "aws" {{\n{extra}  region = {region}\n}}\n'


@pytest.mark.parametrize("region", ["var.region", '"${var.region}"', "var.region # the default"])
def test_a_plain_variable_gives_the_region(region: str) -> None:
    assert found(aws(region)) == {"aws": "eu-west-1"}


@pytest.mark.parametrize(
    "region",
    [
        'var.region == "eu-west-1" ? "us-east-1" : var.region',
        'replace(var.region, "1", "2")',
        '"${var.region}b"',
        "var.region[0]",
        "var.regions.main",
        "local.region",
        '"eu-west-1"',  # a constant: the plan says it itself
        "var.n",
        "var.unknown",
    ],
)
def test_anything_else_does_not(region: str) -> None:
    assert found(aws(region)) == {}


def test_each_alias_has_its_own() -> None:
    both = aws("var.region") + aws("var.other", "us")
    assert found(both) == {"aws": "eu-west-1", "aws.us": "us-east-1"}


def test_blocks_that_differ_give_nothing() -> None:
    """An override file, for example."""
    assert found(aws("var.region"), aws("var.other")) == {}
    assert found(aws("var.region"), aws('"us-east-1"')) == {}


def test_only_the_planned_directory_counts_and_all_of_it_is_read() -> None:
    assert found(aws("var.region"), root="app") == {"aws": "eu-west-1"}
    assert found(aws("var.region"), root="app", **{"main.tf": aws("var.other")}) == {
        "aws": "eu-west-1"
    }
    assert found(aws("var.region"), root="app", **{"app/x.tf": "{{{"}) == {}
    assert found(aws("var.region"), root="app", **{"app/x.tf": None}) == {}


def test_json_syntax() -> None:
    doc = '{"provider": {"aws": {"region": "${var.region}"}}}'
    assert found(doc, name="main.tf.json") == {"aws": "eu-west-1"}


def test_a_side_without_its_code_says_nothing() -> None:
    v = {"instance_type": "m5.large"}
    doc = d.plan(
        [d.change("aws_instance.a", "create", None, v)],
        configs=[d.config("aws_instance.a")],
        region=d.refs("var.region"),
        variables=VALUES,
    )
    side = planjson.changes(doc).after
    code = {"main.tf": aws("var.region") + 'resource "aws_instance" "a" {}\n'}
    for files, region in ((code, "eu-west-1"), ({}, None), ({"other.tf": aws("var.region")}, None)):
        there = locate.with_regions(side, files, None)
        assert planjson.region(there.instances[0], there) == region


def test_a_sibling_directory_does_not_stand_in_for_one_that_cannot_be_read() -> None:
    v = {"instance_type": "m5.large"}
    doc = d.plan(
        [d.change("aws_instance.a", "create", None, v)],
        configs=[d.config("aws_instance.a")],
        region=d.refs("var.region"),
        variables=VALUES,
    )
    side = planjson.changes(doc).after
    dev = {"dev/main.tf": aws("var.region") + 'resource "aws_instance" "a" {}\n'}
    for prod in ({"prod/main.tf": "{{"}, {"prod/main.tf": None}, {"prod/main.tf.json": "{}"}):
        there = locate.with_regions(side, dev | prod, None)
        assert planjson.region(there.instances[0], there) is None, prod
        known = locate.with_regions(side, dev | prod, "dev")
        assert planjson.region(known.instances[0], known) == "eu-west-1"
