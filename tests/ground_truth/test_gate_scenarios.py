"""M6.5 acceptance: the gate on four PRs against the seed-42 estate (offline, provider mirror)."""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.core import hcl
from emissiongate.estate import terraform as tfw
from emissiongate.orchestrator.gate import Gate
from emissiongate.orchestrator.publish import load_evaluation

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.tofu, pytest.mark.slow]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture(scope="module")
def pr_repo(tmp_path_factory, estate) -> Path:
    repo = tmp_path_factory.mktemp("estate-repo")
    for f in estate.tf_dir.glob("*.tf"):
        shutil.copy2(f, repo / f.name)
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "gate-test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "estate")

    def branch(name: str, files: dict[str, str]) -> None:
        _git(repo, "checkout", "-q", "-b", name, "main")
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8", newline="\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", name)
        _git(repo, "checkout", "-q", "main")

    fleet = tfw.asg_blocks(
        "gpu-fleet", "us-east-1", "g5.2xlarge", 2, {"Environment": "staging", "Owner": "ml"}
    )
    branch("gpu", {"gpu_fleet.tf": hcl.render_file(fleet, "# synthetic: true")})
    lw = (estate.tf_dir / "legacy_worker.tf").read_text(encoding="utf-8")
    scaled = lw
    for key in ("max_size", "desired_capacity", "min_size"):
        scaled = hcl.set_attribute(
            scaled, "resource", ("aws_autoscaling_group", "legacy_worker"), key, "10"
        )
    branch("scale", {"legacy_worker.tf": scaled})
    branch("tags", {"legacy_worker.tf": lw.replace('"data"', '"data-platform"')})
    # the screen reads this (it never evaluates), so the error comes from tofu's own plan
    branch("broken", {"broken.tf": 'resource "aws_instance" "b" {\n  ami = 1 +\n}\n'})
    branch("unsafe", {"leak.tf": 'data "aws_caller_identity" "me" {}\n'})
    # E1 hostile pull requests (THREAT_MODEL B1)
    gpu = hcl.render_file(fleet, "# synthetic: true")
    branch("hidden", {"gpu_fleet.tf": gpu, ".gitattributes": "gpu_fleet.tf export-ignore\n"})
    branch(
        "module-leak",
        {
            "mod.tf": 'module "m" {\n  source = "./modules/m"\n}\n',
            "modules/m/main.tf": 'data "aws_caller_identity" "me" {}\n',
        },
    )
    branch(
        "module-fleet",
        {
            "mod.tf": 'module "ml" {\n  source = "./modules/ml"\n}\n',
            # in the module, the default provider and no variables
            "modules/ml/main.tf": re.sub(r"\n *provider +=.*", "", gpu).replace(
                "var.ami_x86_64", '"ami-0synthetic"'
            ),
        },
    )
    branch("json", {"leak.tf.json": '{"data": {"aws_caller_identity": {"me": {}}}}\n'})
    branch("json-ok", {"team.tf.json": '{"locals": {"team": "platform"}}\n'})
    # Written for real AWS: no dummy keys or skip_* flags. With no credentials anywhere in tofu's
    # environment, this plans only if the gate's offline override is applied (ADR-0024).
    real = "".join(
        f'provider "aws" {{\n{alias}  region = "{region}"\n}}\n\n'
        for alias, region in [
            ("", "eu-west-1"),
            ('  alias  = "eu_west_1"\n', "eu-west-1"),
            ('  alias  = "eu_west_2"\n', "eu-west-2"),
            ('  alias  = "us_east_1"\n', "us-east-1"),
            ('  alias  = "us_west_2"\n', "us-west-2"),
        ]
    )
    branch("real-provider", {"providers.tf": real})
    branch(
        "template-leak",
        {
            "boot.tf": 'locals {\n  boot = templatefile("${path.module}/boot.tpl", {})\n}\n',
            "boot.tpl": '${file("/proc/self/environ")}\n',
        },
    )
    return repo


def _gate(tmp: Path, estate, repo: Path, head: str, config: str | None = None):
    if config is not None:
        (tmp / "config.yml").write_text(f"version: 1\n{config}\n", encoding="utf-8")
    settings = dataclasses.replace(
        load_settings(ROOT),
        cwd=ROOT,
        data_dir=estate.data_dir,
        runs_dir=tmp / "runs",
        org_config=tmp / "config.yml" if config is not None else None,
    )
    return Gate(settings, repo, "main", head).run()


def test_new_gpu_fleet_requires_acknowledgement(tmp_path, estate, pr_repo) -> None:
    run = _gate(tmp_path, estate, pr_repo, "gpu")
    r = run.result
    assert r.status == "ack_required"
    assert r.net_kg_co2e_yr == pytest.approx(683.517, abs=5e-3)
    assert r.net_kg_co2e_yr_low == pytest.approx(263.097, abs=5e-3)
    assert r.net_kg_co2e_yr_high == pytest.approx(1103.937, abs=5e-3)
    assert run.comment and "<!-- emissiongate-gate -->" in run.comment
    assert "assumed" in run.comment and "263.1" in run.comment
    sched = next(s for s in r.suggestions if s.template == "schedule")
    assert sched.plan_ok and sched.basis == "assumed"
    assert sched.kg_co2e_yr_delta_low is not None and sched.kg_co2e_yr_delta_high is not None
    assert sched.ledger_event_id and r.projection_event_id
    prediction = json.loads((run.run_dir / "prediction.json").read_text())
    assert prediction["head_sha"] == r.head_sha
    assert run.exit_code == 0  # without --post the gate only prints
    # The artefact the separate publish step reads (GATE §5) round-trips through its loader.
    ev, _, _ = load_evaluation(run.run_dir / "evaluation.json")
    assert ev.result.status == "ack_required" and ev.result.head_sha == r.head_sha
    assert ev.comment and ev.result.accepted_by is None
    (address,) = [p.address for p in r.projections]
    assert {b.path for b in ev.sources[address]} == {"gpu_fleet.tf"}  # for annotations


def test_scale_out_warns_and_suggests_graviton(tmp_path, estate, pr_repo) -> None:
    r = _gate(tmp_path, estate, pr_repo, "scale").result
    assert r.status == "pass_with_warning"
    assert r.net_kg_co2e_yr == pytest.approx(59.195, abs=5e-3)
    g = next(s for s in r.suggestions if s.template == "graviton")
    assert g.plan_ok
    assert g.kg_co2e_yr_delta_vs_head == pytest.approx(-232.217, abs=5e-3)


@pytest.mark.parametrize(
    ("config", "note"),
    [
        ("protected_tags: [{key: Owner, values: [ml], action: refuse}]", "tag:Owner=ml"),
        ("required_tags: [CostCentre]", "missing-tag:CostCentre"),
        (
            "suppressions: [{resource_id: aws_autoscaling_group.gpu_fleet, intervention: '*'}]",
            None,
        ),
    ],
)
def test_guardrails_hold_for_suggestions_too(
    tmp_path, estate, pr_repo, config: str, note: str | None
) -> None:
    """Without the configuration this change gets a schedule suggestion (the test above)."""
    run = _gate(tmp_path, estate, pr_repo, "gpu", config)
    assert run.result.status == "ack_required" and run.result.suggestions == []
    assert run.result.net_kg_co2e_yr == pytest.approx(683.517, abs=5e-3)  # still measured
    notes = [n for n in run.notes if "limited by policy" in n]
    assert (note in notes[0]) if note else (notes == [])


def test_tags_only_still_states_coverage(tmp_path, estate, pr_repo) -> None:
    run = _gate(tmp_path, estate, pr_repo, "tags")
    assert run.result.status == "pass"
    assert run.comment and "**Coverage:** 1 changed resource seen · 0 quantified" in run.comment
    assert "1 not assessed" in run.comment


def test_gitattributes_cannot_hide_a_new_fleet(tmp_path, estate, pr_repo) -> None:
    run = _gate(tmp_path, estate, pr_repo, "hidden")
    assert run.result.status == "ack_required"
    assert run.result.net_kg_co2e_yr == pytest.approx(683.517, abs=5e-3)


def test_a_fleet_in_a_local_module_is_seen(tmp_path, estate, pr_repo) -> None:
    """The same fleet as `gpu`, moved into a module. It used to be missing from the result."""
    r = _gate(tmp_path, estate, pr_repo, "module-fleet").result
    assert r.status == "ack_required"
    (p,) = r.projections
    assert p.address == "module.ml.aws_autoscaling_group.gpu_fleet"
    assert p.kwh_yr_delta == pytest.approx(1871.993, abs=5e-3)  # as G5, in another region


@pytest.mark.parametrize("head", ["module-leak", "json", "template-leak"])
def test_unscreened_code_is_not_planned(tmp_path, estate, pr_repo, head) -> None:
    run = _gate(tmp_path, estate, pr_repo, head)
    assert run.result.status == "not_evaluated"
    assert "safety" in (run.comment or "")


def test_provider_written_for_real_aws_plans_offline(tmp_path, estate, pr_repo) -> None:
    run = _gate(tmp_path, estate, pr_repo, "real-provider")
    assert run.result.status == "pass", run.result.reason


def test_screened_json_configuration_is_planned(tmp_path, estate, pr_repo) -> None:
    run = _gate(tmp_path, estate, pr_repo, "json-ok")
    assert run.result.status == "pass", run.result.reason


def test_data_source_is_not_planned(tmp_path, estate, pr_repo) -> None:
    run = _gate(tmp_path, estate, pr_repo, "unsafe")
    assert run.result.status == "not_evaluated"
    assert "safety" in (run.comment or "")


def test_invalid_hcl_is_not_evaluated_and_passes(tmp_path, estate, pr_repo) -> None:
    run = _gate(tmp_path, estate, pr_repo, "broken")
    assert run.result.status == "not_evaluated"
    assert run.exit_code == 0
    assert "Invalid expression" in (run.comment or "")
