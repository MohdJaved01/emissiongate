"""10,000 resources in one plan stay within the budgets of ADR-0062: 60 seconds and 1.5 GiB."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from bigplan import big_plan, many_groups, unsaid_indexes

from emissiongate.agents import diff_collector
from emissiongate.core import planjson

HERE = Path(__file__).parent
SECONDS, MIB = 60, 1536
GITHUB_COMMENT, GITHUB_SUMMARY = 65536, 65535  # characters


@pytest.mark.parametrize(
    ("plan", "quantified"),
    [(lambda: big_plan(10_000), 300), (lambda: many_groups(2_500), 2_500)],
    ids=["real modules", "groups that refer to others"],
)
def test_ten_thousand_resources(tmp_path: Path, plan, quantified: int) -> None:
    file = tmp_path / "plans" / "plan.json"
    file.parent.mkdir()
    with file.open("w", encoding="utf-8") as f:
        json.dump(plan(), f, separators=(",", ":"))
    (tmp_path / "estate" / ".git").mkdir(parents=True)
    done = subprocess.run(
        [sys.executable, "-W", "ignore", str(HERE / "child.py"), str(file), str(tmp_path)],
        env={**os.environ, "EG_RUNS_DIR": str(tmp_path / "runs")},
        capture_output=True,
        text=True,
        timeout=5 * SECONDS,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout.splitlines()[-1])
    print(out)
    assert out["status"] == out["published"] == "ack_required"
    assert out["quantified"] >= quantified
    assert out["evaluate_seconds"] + out["publish_seconds"] < SECONDS, out
    assert out["peak_mib"] < MIB, out
    assert out["comment_characters"] < GITHUB_COMMENT
    assert out["summary_characters"] < GITHUB_SUMMARY


def test_a_plan_whose_references_multiply_is_refused_soon() -> None:
    """Not read for minutes: 5,000 groups that can each mean 5,000 templates."""
    start = time.monotonic()
    with pytest.raises(planjson.PlanError, match="index it does not say"):
        diff_collector.view(planjson.changes(unsaid_indexes(5_000)).after)
    assert time.monotonic() - start < SECONDS
    assert len(diff_collector.view(planjson.changes(unsaid_indexes(500)).after).units) == 500
