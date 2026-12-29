"""The rules for `main` and for release tags, kept as files (ADR-0057, THREAT_MODEL B8).

GitHub enforces them only after the owner has switched them on (docs/MAINTAINING.md). What these
tests keep true is that the files say what the ADR says, and that every check they ask for exists.
"""

from __future__ import annotations

import itertools
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / ".github" / "rulesets"
WORKFLOWS = ROOT / ".github" / "workflows"
GITHUB_ACTIONS = 15368  # the id of GitHub's own app: a check of that name from elsewhere is not it


def _ruleset(name: str) -> dict:
    doc = json.loads((RULES / f"{name}.json").read_text(encoding="utf-8"))
    assert doc["name"] == name and doc["enforcement"] == "active"
    return doc


def _rules(doc: dict) -> dict[str, dict]:
    return {r["type"]: r.get("parameters", {}) for r in doc["rules"]}


def _names(job_id: str, job: dict) -> set[str]:
    """The names GitHub gives to the checks of a job: one for each entry of its matrix."""
    matrix = job.get("strategy", {}).get("matrix")
    if not matrix:
        return {job_id}
    if "include" in matrix:
        return {f"{job_id} ({', '.join(str(v) for v in x.values())})" for x in matrix["include"]}
    return {f"{job_id} ({', '.join(map(str, x))})" for x in itertools.product(*matrix.values())}


def test_every_check_of_a_pull_request_is_required_and_exists() -> None:
    wanted = _rules(_ruleset("main"))["required_status_checks"]["required_status_checks"]
    assert {c["integration_id"] for c in wanted} == {GITHUB_ACTIONS}
    there = set()
    # The other workflows run only for the paths they are about.
    for name in ("ci.yml", "security.yml", "sign-off.yml"):
        wf = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
        assert "pull_request" in wf[True] and not (wf[True]["pull_request"] or {}).get("paths")
        for job_id, job in wf["jobs"].items():
            assert "name" not in job, f"{name}: {job_id} would have another name on GitHub"
            if "if" in job:  # does not run on every pull request, so it must not be waited for
                assert "pull_request" in job["if"] or "schedule" in job["if"]
                continue
            there |= _names(job_id, job)
    assert {c["context"] for c in wanted} == there


def test_nobody_rewrites_main_or_goes_past_its_rules() -> None:
    doc = _ruleset("main")
    rules = _rules(doc)
    assert doc["bypass_actors"] == [] and doc["target"] == "branch"
    assert doc["conditions"]["ref_name"] == {"include": ["~DEFAULT_BRANCH"], "exclude": []}
    assert {"deletion", "non_fast_forward", "pull_request", "code_scanning"} <= set(rules)
    assert rules["pull_request"]["allowed_merge_methods"] == ["merge"]  # the history is evidence


def test_a_release_tag_is_made_by_an_administrator_and_then_stays() -> None:
    kept, made = _ruleset("release-tags-are-kept"), _ruleset("release-tags-are-made-by-admins")
    for doc in (kept, made):
        assert doc["target"] == "tag"
        assert doc["conditions"]["ref_name"] == {"include": ["refs/tags/v*"], "exclude": []}
    assert set(_rules(kept)) == {"deletion", "non_fast_forward", "update"}
    assert kept["bypass_actors"] == []
    assert set(_rules(made)) == {"creation"}
    (admin,) = made["bypass_actors"]
    assert (admin["actor_type"], admin["actor_id"]) == ("RepositoryRole", 5)


def test_updates_are_proposed_for_everything_pinned_by_a_bot() -> None:
    doc = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    by = {u["package-ecosystem"]: u for u in doc["updates"]}
    assert set(by) == {"uv", "docker", "github-actions", "pip"}
    assert set(by["github-actions"]["directories"]) == {
        "/",
        "/estate-repo/.github/workflows",
        "/examples/workflows",
        "/examples/repositories/forks/repository/.github/workflows",
        "/examples/repositories/plan-json/repository/.github/workflows",
    }


def test_no_workflow_merges_by_itself() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"gh pr (merge|review)|enable.?auto.?merge", text, re.I), path.name
