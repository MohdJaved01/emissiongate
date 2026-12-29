"""A plan without its secrets, that the gate reads in the same way (ADR-0073)."""

from __future__ import annotations

import ast
import dataclasses
import gzip
import json
import re
from pathlib import Path

import plandocs as d
import pytest
from typer.testing import CliRunner

from emissiongate.agents import diff_collector
from emissiongate.cli import app
from emissiongate.core import planjson, runs
from emissiongate.core.planstrip import KEPT, READ, strip

PLANS = Path(__file__).resolve().parents[1] / "corpus" / "plans"
KEY = b"made up for a test"
SECRET = "hunter2-secret"
OURS = {"coordinator", "coordinators", "data", "dedicated_master", "fargate", "instance", "masters"}
OURS |= {"abcdefghijklmnopqrstuvwxyz", "nodes", "units", "warm"}


def seen(doc: dict) -> tuple[object, ...]:
    """What the gate makes of a plan, without the raw values that it only compares."""
    sides = planjson.changes(doc)
    before, after = (diff_collector.view(side) for side in (sides.before, sides.after))
    found = diff_collector.compare(before, after)

    def plain(units: dict) -> dict:
        return {k: dataclasses.replace(u, raw=()) for k, u in units.items()}

    return plain(found.before), plain(found.after), found.changes, sides.drifted


@pytest.mark.parametrize("name", sorted(p.name for p in PLANS.glob("*.json.gz")))
def test_the_gate_sees_the_same_in_real_plans(name: str) -> None:
    raw = gzip.decompress((PLANS / name).read_bytes())
    assert seen(strip(raw, KEY)) == seen(planjson.load(raw))


def _plan() -> dict:
    db = {"instance_class": "db.m5.large", "password": SECRET, "engine": "postgres"}
    server = d.template() | {"user_data": SECRET, "metadata_options": [{"x": [SECRET, 4711]}]}
    call = {
        "source": f"git::https://x:{SECRET}@example.invalid/m.git",
        "expressions": {"token": {"constant_value": SECRET}, "n": {"references": ["var.n"]}},
        "module": {"variables": {"token": {"default": SECRET}}},
    }
    doc = d.plan(
        [
            d.change("aws_db_instance.a", "update", db, db | {"instance_class": "db.m5.xlarge"}),
            d.change("aws_launch_template.t", "update", server, server | {"user_data": "new"}),
            d.change(
                "aws_instance.b",
                "create",
                None,
                {"instance_type": SECRET},
                after_sensitive={"instance_type": True},
            ),
        ],
        configs=[d.config("aws_db_instance.a", {"password": {"constant_value": SECRET}})],
        variables={"pass": {"value": SECRET}, "region": {"value": "eu-west-1"}},
        prior_state={"values": SECRET},
        output_changes={"o": {"after": SECRET}},
    )
    doc["configuration"]["root_module"]["module_calls"] = {"m": call}
    aws = doc["configuration"]["provider_config"]["aws"]
    aws["expressions"]["secret_key"] = {"constant_value": SECRET}
    return doc


def test_no_secret_is_left() -> None:
    out = json.dumps(strip(d.raw(_plan()), KEY))
    assert SECRET not in out and "4711" not in out and "hunter2" not in out
    assert "db.m5.xlarge" in out and "eu-west-1" in out  # what it is about is there


@pytest.mark.parametrize(
    ("address", "values"),
    [
        ("random_string.db", {"id": SECRET, "result": SECRET}),  # and the provider marks neither
        ("random_id.gossip", {"id": SECRET, "b64_url": SECRET}),
        ("aws_ssm_parameter.x", {"id": SECRET, "name": SECRET, "value": SECRET}),
        ("aws_db_instance.a", {"parameters": {"name": SECRET, "id": SECRET, "tags": SECRET}}),
        ("aws_instance.a", {"tags": {"k": SECRET}, "metadata": [{"type": SECRET}]}),
    ],
)
def test_a_secret_under_a_common_name_is_marked(address: str, values: dict) -> None:
    masks = {"after_sensitive": {"tags": True}} if "tags" in values else {}
    written = {k: {"constant_value": v} for k, v in values.items() if k != "tags"}
    doc = d.plan(
        [d.change(address, "create", None, values, **masks)],
        configs=[d.config(address, written | {"references": {"constant_value": SECRET}})],
    )
    doc["configuration"]["root_module"]["module_calls"] = {
        "m": {
            "source": "./m",
            "expressions": {
                "references": {"constant_value": SECRET},
                "name": {"constant_value": SECRET},
                "block": [{"references": {"constant_value": SECRET}}],
            },
            "module": {},
        }
    }
    assert SECRET not in json.dumps(strip(d.raw(doc), KEY))


def test_the_keys_of_what_the_plan_calls_sensitive_are_not_shown() -> None:
    change = d.change(
        "aws_instance.a", "create", None, {"m": {SECRET: "x"}}, after_sensitive={"m": True}
    )
    assert SECRET not in json.dumps(strip(d.raw(d.plan([change])), KEY))


def test_what_changed_can_still_be_seen() -> None:
    doc = _plan()
    assert seen(strip(d.raw(doc), KEY)) == seen(doc)


def test_the_marks_of_two_runs_cannot_be_compared() -> None:
    raw = d.raw(_plan())
    assert strip(raw, KEY) == strip(raw, KEY) != strip(raw, b"another")


def test_the_command_prints_it_and_refuses_what_is_no_plan(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    path.write_bytes(d.raw(_plan()))
    done = [CliRunner().invoke(app, ["plan-strip", str(path)]) for _ in range(2)]
    assert done[0].exit_code == 0 and SECRET not in done[0].output
    assert planjson.load(done[0].stdout.encode()) and done[0].stdout != done[1].stdout
    path.write_text(f'{{"a": "{SECRET}"}}', encoding="utf-8")
    refused = CliRunner().invoke(app, ["plan-strip", str(path)])
    assert refused.exit_code == 2 and SECRET not in refused.output


def test_what_the_engine_reads_is_kept() -> None:
    """A new attribute in `core/runs.py` has to be added to `KEPT`, or be named here."""
    source = Path(runs.__file__).read_text(encoding="utf-8")
    words = {
        n.value
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and re.fullmatch(r"[a-z][a-z_]{2,}", n.value)
    }
    types = {w for w in words if w.startswith("aws_")}
    assert types - runs.USAGE_BASED <= READ
    ours = types | OURS
    assert words - KEPT - ours == set()
