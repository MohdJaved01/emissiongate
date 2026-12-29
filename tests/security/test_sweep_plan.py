"""A whole run of the sweep on a customer's plan, which has secrets in plain text (ADR-0067)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import plandocs as d
import pytest

from emissiongate.config import load_settings
from emissiongate.core.factors import Factors
from emissiongate.orchestrator.machine import Machine

HOURS = 35 * 24
WEB, TEMPLATE = "aws_autoscaling_group.web", "aws_launch_template.t"
CODE = """resource "aws_launch_template" "t" {
  instance_type = "m5.2xlarge"
}
resource "aws_autoscaling_group" "web" {
  launch_template {
    id = aws_launch_template.t.id
  }
}
"""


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


def _run(tmp_path: Path, factors: Factors, monkeypatch: pytest.MonkeyPatch, **env: str):  # type: ignore[no-untyped-def]
    """A run in a customer's repository, on a machine without OpenTofu."""
    code, data = tmp_path / "code", tmp_path / "data"
    code.mkdir()
    data.mkdir()
    (code / "main.tf").write_text(CODE, encoding="utf-8")
    _metrics(data, "web")
    for key, value in ({"EG_DATA_ORIGIN": "customer"} | env).items():
        monkeypatch.setenv(key, value)
    settings = replace(
        load_settings(tmp_path),
        data_dir=data,
        estate_dir=code,
        runs_dir=tmp_path / "runs",
        tofu_bin="tofu-is-not-here",
    )
    old = d.template(tags={}, tags_all={}, tag_specifications=[])
    old["user_data"] = "synthetic-password-1"
    plan = tmp_path / "plan.json"
    tag = {"key": "Environment", "value": "prod", "propagate_at_launch": True}
    web = d.asg()
    web["tag"] = [*web["tag"], tag]
    doc = d.plan(
        [d.change(WEB, "no-op", web, web), d.change(TEMPLATE, "no-op", old, old)],
        configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
    )
    plan.write_bytes(d.raw(doc))
    clock = lambda: datetime(2026, 10, 5, tzinfo=UTC)  # noqa: E731
    return Machine(settings, "offline", 42, "a person", clock=clock, plan=plan).run()


def test_a_customers_plan_gives_figures_without_opentofu(
    tmp_path: Path, factors: Factors, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No price file and no OpenTofu: the figures are there, the cost is unknown, no fix is made,
    and every page says whose data it is."""
    result = _run(tmp_path, factors, monkeypatch)
    m = result.manifest
    assert (m.final_state, m.data_origin, m.price_source) == ("DONE", "customer", None)
    assert result.records["web"].kg_co2e_yr > 0 and result.drafts == []
    assert result.strategy.candidates
    assert any("no fix was made" in n for n in m.notes)
    report = (result.run_dir / "report.html").read_text(encoding="utf-8")
    assert "Customer data." in report and "unknown" in report and "no fix was made" in report
    assert "synthetic" not in report.lower()


def test_nothing_from_inside_the_plan_is_kept(
    tmp_path: Path, factors: Factors, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _run(tmp_path, factors, monkeypatch).run_dir
    kept = [p for p in run_dir.rglob("*") if p.is_file()]
    assert len(kept) > 3
    assert not [p.name for p in kept if b"synthetic-password-1" in p.read_bytes()]


def test_a_plan_needs_to_say_whose_data_it_is(tmp_path: Path) -> None:
    settings = replace(load_settings(tmp_path), data_origin=None)
    with pytest.raises(ValueError, match="EG_DATA_ORIGIN"):
        Machine(settings, "offline", 42, "a person", plan=tmp_path / "plan.json")
