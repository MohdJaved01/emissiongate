"""Plan-JSON mode on plans OpenTofu writes (ADR-0031): the seed-42 estate with `legacy-worker`
scaled from 6 to 10, as in GATE §2 (G6). The same change gives the same figures in every mode."""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.core import hcl
from emissiongate.orchestrator.gate import Gate, GateRun, PlanFiles
from emissiongate.tools import tf

ROOT = Path(__file__).resolve().parents[2]
WORKER = "aws_autoscaling_group.legacy_worker"
pytestmark = [pytest.mark.tofu, pytest.mark.slow]


@pytest.fixture(scope="module")
def plans(tmp_path_factory, estate, tofu_cfg) -> Path:
    """base.json and head.json, each planned from an empty state, and real.json: the head planned
    against a state that says the base is running. Nothing is applied: the state is written here,
    from the values OpenTofu planned."""
    out = tmp_path_factory.mktemp("plans")
    head = out / "head"
    shutil.copytree(estate.tf_dir, head)
    text = (head / "legacy_worker.tf").read_text(encoding="utf-8")
    for key in ("max_size", "desired_capacity", "min_size"):
        text = hcl.set_attribute(
            text, "resource", ("aws_autoscaling_group", "legacy_worker"), key, "10"
        )
    (head / "legacy_worker.tf").write_text(text, encoding="utf-8", newline="\n")
    base = _plan(tofu_cfg, estate.tf_dir)
    state = json.dumps(_state(base))
    for name, plan in (
        ("base", base),
        ("head", _plan(tofu_cfg, head)),
        ("real", _plan(tofu_cfg, head, state)),
    ):
        (out / f"{name}.json").write_text(json.dumps(plan), encoding="utf-8")
    return out


def _plan(cfg: tf.TofuConfig, directory: Path, state: str | None = None) -> dict:
    with tf.Workspace(cfg, directory) as ws:
        if state is not None:
            ws.add_file("terraform.tfstate", state)
        result, plan = ws.plan_json()
        assert plan is not None, result.stderr_tail
        return plan


def _state(plan: dict) -> dict:
    """A synthetic state in which everything `plan` would create exists."""
    config = {r["address"]: r for r in plan["configuration"]["root_module"]["resources"]}
    resources: dict[str, dict] = {}
    for r in plan["planned_values"]["root_module"]["resources"]:
        address = f"{r['type']}.{r['name']}"
        values = r["values"] | {"id": f"synthetic-{r['name']}-{r.get('index', '')}".rstrip("-")}
        template = f"lt-0synthetic{r['name'].replace('_', '')}"  # the provider checks its shape
        if r["type"] == "aws_launch_template":
            values |= {"id": template, "latest_version": 1, "default_version": 1}
        if r["type"] == "aws_db_instance":
            values |= {"multi_az": bool(values.get("multi_az"))}  # AWS always fills this in
        if r["type"] == "aws_autoscaling_group":
            block = values["launch_template"][0]
            values["launch_template"] = [block | {"id": template, "name": values["name"]}]
        _, _, alias = config[address]["provider_config_key"].partition(".")
        provider = f'provider["{r["provider_name"]}"]' + (f".{alias}" if alias else "")
        instance = {"schema_version": r["schema_version"], "attributes": values}
        if "index" in r:
            instance["index_key"] = r["index"]
        entry = {"mode": "managed", "type": r["type"], "name": r["name"], "provider": provider}
        resources.setdefault(address, entry | {"instances": []})["instances"].append(instance)
    return {
        "version": 4,
        "terraform_version": "1.10.0",
        "serial": 1,
        "lineage": "synthetic",
        "outputs": {},
        "resources": list(resources.values()),
    }


def _gate(tmp: Path, estate, files: PlanFiles) -> GateRun:
    settings = dataclasses.replace(
        load_settings(ROOT), cwd=ROOT, data_dir=estate.data_dir, runs_dir=tmp / "runs"
    )
    return Gate(settings, None, "b" * 40, "a" * 40, plans=files).run()


def test_a_plan_against_real_state(tmp_path, estate, plans) -> None:
    doc = json.loads((plans / "real.json").read_bytes())
    actions = {c["address"]: c["change"]["actions"] for c in doc["resource_changes"]}
    assert actions[WORKER] == ["update"]  # it was planned against that state, not from nothing
    r = _gate(tmp_path, estate, PlanFiles(plan=plans / "real.json")).result
    assert r.net_kg_co2e_yr == pytest.approx(59.195, abs=5e-3)
    (p,) = r.projections
    assert (p.address, p.basis) == (WORKER, "observed_projected")
    assert p.kg_co2e_yr_before == pytest.approx(393.593, abs=5e-3)
    assert r.status == "pass_with_warning" and r.suggestions == []


def test_two_plans(tmp_path, estate, plans) -> None:
    files = PlanFiles(base=plans / "base.json", head=plans / "head.json")
    r = _gate(tmp_path, estate, files).result
    assert r.net_kg_co2e_yr == pytest.approx(59.195, abs=5e-3)
    assert [p.address for p in r.projections] == [WORKER]
    assert r.status == "pass_with_warning"


def test_a_plan_from_an_empty_state_creates_everything(tmp_path, estate, plans) -> None:
    """What someone gets who plans without their backend: every resource is new. Never a pass."""
    r = _gate(tmp_path, estate, PlanFiles(plan=plans / "head.json")).result
    assert r.status == "ack_required"
    assert {c.change for c in r.changes} == {"added"}
