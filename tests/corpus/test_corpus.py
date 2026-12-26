"""How much of real plans the gate can put a figure on (ADR-0021, ADR-0037).

The plans in `plans/` were made by `build.py` from the examples of public modules. This test needs
no network and no OpenTofu.
"""

from __future__ import annotations

import gzip
import json
from collections import Counter
from pathlib import Path

import build
import pytest

from emissiongate.agents import diff_collector
from emissiongate.contracts import Fact
from emissiongate.core import energy, figures, planjson, runs
from emissiongate.core.factors import Factors
from emissiongate.orchestrator.gate import _side

PLANS = Path(__file__).resolve().parent / "plans"
GATE = {"assumed_utilisation_band": [0.10, 0.90], "assumed_gpu_utilisation": 0.50}
TARGET = 0.90  # ADR-0021: of EC2, Auto Scaling groups, RDS and EBS
TYPE_TARGET = 0.95
TARGET_TYPES = {
    "aws_instance",
    "aws_spot_instance_request",
    "aws_autoscaling_group",
    "aws_db_instance",
    "aws_rds_cluster",
    "aws_rds_cluster_instance",
    "aws_ebs_volume",
}


def manifest() -> list[dict]:
    found = []
    for path in sorted(PLANS.glob("manifest-*.json")):
        found += json.loads(path.read_text(encoding="utf-8"))
    return found


def units(name: str) -> dict[str, diff_collector.Unit]:
    doc = planjson.load(gzip.decompress((PLANS / name).read_bytes()))
    sides = planjson.changes(doc)
    views = (diff_collector.view(side) for side in (sides.before, sides.after))
    return diff_collector.compare(*views).after


def problem(u: diff_collector.Unit, factors: Factors) -> str | None:
    """Why a resource has no figure, or None when it has one."""
    if u.missing or not u.region:
        return ", ".join([*u.missing, *([] if u.region else ["region"])])
    if u.tf_type in diff_collector.STORAGE_TYPES:
        energy.storage(factors, u.storage_gb / 1000, u.storage_type)
        factors.region_g_per_kwh(u.region)
        return None
    fact = Fact(address=u.address, kind="compute", after=_side(u))
    p = figures.figure(fact, factors, GATE, None)
    return None if p.quantified else p.reason


def measure() -> tuple[Counter, dict[str, str]]:
    factors = Factors.load()
    counts: Counter = Counter()
    gaps: dict[str, str] = {}
    for entry in manifest():
        if entry["tofu"] != build.NEWEST or "file" not in entry:
            continue
        for address, u in units(entry["file"]).items():
            why = problem(u, factors)
            counts[u.tf_type in TARGET_TYPES, why is None] += 1
            if why is not None:
                gaps[f"{entry['repository'].split('/')[1]}/{entry['example']}: {address}"] = why
    return counts, gaps


@pytest.fixture(scope="module")
def coverage() -> tuple[Counter, dict[str, str]]:
    return measure()


def test_the_target_types_are_quantified(coverage: tuple[Counter, dict]) -> None:
    counts, gaps = coverage
    seen = counts[True, True] + counts[True, False]
    assert seen >= 60
    assert counts[True, True] / seen >= TARGET, gaps


def test_the_factors_cover_the_instance_types() -> None:
    """ADR-0021's second target, for E4: of the types the plans name, those we have a factor for."""
    factors = Factors.load()
    named: set[str] = set()
    for entry in manifest():
        if entry["tofu"] == build.NEWEST and "file" in entry:
            for u in units(entry["file"]).values():
                named |= {t for g in u.nodes for t, _ in g.options}
                if u.instance_type and u.tf_type not in diff_collector.STORAGE_TYPES:
                    named.add(u.instance_type)
    missing = sorted(t for t in named if not factors.has_instance(t))
    assert len(named) >= 30
    assert 1 - len(missing) / len(named) >= TYPE_TARGET, missing


def test_every_gap_is_one_we_know(coverage: tuple[Counter, dict]) -> None:
    """A new gap is a regression or a new kind of input, and a closed one belongs in the docs."""
    known = json.loads((PLANS / "gaps.json").read_text(encoding="utf-8"))
    assert coverage[1] == known


def test_other_versions_read_the_same() -> None:
    """The same example planned by the oldest supported OpenTofu, one in between and the newest."""
    by_example: dict[tuple[str, str], dict[str, dict]] = {}
    for e in manifest():
        if "file" in e:
            by_example.setdefault((e["repository"], e["example"]), {})[e["tofu"]] = {
                a: (u.attrs(), u.missing) for a, u in units(e["file"]).items()
            }
    several = {k: v for k, v in by_example.items() if len(v) > 1}
    assert {len(v) for v in several.values()} == {3} and len(several) >= 2
    for versions in several.values():
        newest = versions.pop(build.NEWEST)
        assert all(other == newest for other in versions.values())


def test_the_builder_keeps_what_the_reader_reads() -> None:
    read = {*runs.READERS, *runs.USAGE_BASED, *diff_collector.STORAGE_TYPES} | {
        "aws_launch_template",
        "aws_launch_configuration",
        "aws_autoscaling_schedule",
        "aws_ecs_task_definition",
        "aws_sagemaker_endpoint_configuration",
    }
    assert not {t for t in read if not build.WHOLE.fullmatch(t)}


def test_no_plan_names_a_real_account_or_resource() -> None:
    for path in PLANS.glob("*.json.gz"):
        text = gzip.decompress(path.read_bytes()).decode()
        assert build.clean(text) == text, path.name


def test_the_plans_are_the_ones_sources_json_names() -> None:
    sources = json.loads((PLANS.parent / "sources.json").read_text(encoding="utf-8"))
    commits = {r["name"]: r["commit"] for r in sources["repositories"]}
    entries = manifest()
    assert {e["repository"] for e in entries} == set(commits)
    assert all(commits[e["repository"]] == e["commit"] for e in entries)
    files = {e["file"] for e in entries if "file" in e}
    assert files == {p.name for p in PLANS.glob("*.json.gz")}


if __name__ == "__main__":  # after new plans: writes the gaps, for a person to read
    text = json.dumps(measure()[1], indent=1, sort_keys=True) + "\n"
    (PLANS / "gaps.json").write_text(text, encoding="utf-8", newline="\n")
