"""M6.5 acceptance: the gate on four PRs against the seed-42 estate (offline, provider mirror)."""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.core import hcl, regions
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
    run = Gate(settings, repo, "main", head).run()
    seconds = json.loads((run.run_dir / "evaluation.json").read_text(encoding="utf-8"))["runtime_s"]
    assert seconds < 60  # the budget of ADR-0062, for every scenario here
    return run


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
            "suppressions: [{resource_id: aws_autoscaling_group.gpu_fleet, intervention: '*', "
            "owner: ml, reason: a test, until: 2099-01-01}]",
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
    notes = [n for n in run.notes if "policy limits" in n]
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


# ---- a monorepo (E3 "done when": three projects, one comment, three sections) ----

PROVIDER = 'provider "aws" {\n  region = %s\n}\n'
FLEET = """resource "aws_launch_template" "web" {
  name_prefix   = "web-"
  image_id      = "ami-0synthetic"
  instance_type = var.type
}

resource "aws_autoscaling_group" "web" {
  min_size           = 1
  max_size           = 20
  desired_capacity   = var.size
  availability_zones = ["eu-west-1a"]
  launch_template {
    id      = aws_launch_template.web.id
    version = aws_launch_template.web.latest_version
  }
}

variable "type" {}
variable "size" {}
"""
MODULE = 'module "web" {{\n  source = "../modules/web"\n  type   = {type}\n  size   = {size}\n}}\n'


@pytest.fixture(scope="module")
def monorepo(tmp_path_factory) -> Path:
    """Four projects, two of them workspaces of one directory. The pull request changes three."""
    repo = tmp_path_factory.mktemp("monorepo")
    variables = 'variable "region" {\n  default = "eu-west-1"\n}\n'
    by_env = 'terraform.workspace == "prod" ? var.size : 1'
    files = {
        "modules/web/main.tf": FLEET,
        "app/main.tf": PROVIDER % "var.region"
        + variables
        + MODULE.format(type='"m5.large"', size=2),
        "data/main.tf": PROVIDER % '"eu-west-1"'
        + 'variable "size" {}\n'
        + MODULE.format(type='"m5.xlarge"', size=by_env),
        "data/env/prod.tfvars": "size = 4\n",
        "data/env/test.tfvars": "size = 4\n",
        "network/main.tf": PROVIDER % '"eu-west-1"'
        + 'resource "aws_vpc" "main" {\n  cidr_block = "10.0.0.0/16"\n}\n',
        "quiet/main.tf": PROVIDER % '"eu-west-1"' + 'data "aws_caller_identity" "me" {}\n',
        ".emissiongate/config.yml": """version: 1
projects:
  - {dir: app}
  - {dir: data, workspace: prod, var_files: [env/prod.tfvars]}
  - {dir: data, workspace: test, var_files: [env/test.tfvars]}
  - {dir: network}
  - {dir: quiet}
""",
    }

    def write(changed: dict[str, str]) -> None:
        for name, text in changed.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8", newline="\n")

    write(files)
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "gate-test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "change")
    write(
        {
            "app/main.tf": files["app/main.tf"].replace("size   = 2", "size   = 6"),
            "data/env/prod.tfvars": "size = 3\n",
            "network/main.tf": files["network/main.tf"].replace("10.0", "10.1"),
        }
    )
    _git(repo, "commit", "-qam", "change")
    return repo


@pytest.mark.parametrize(
    "ci",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                sys.platform == "win32", reason="there each plan would copy the provider"
            ),
        ),
    ],
)
def test_a_monorepo_gets_one_comment_with_a_section_for_each_changed_project(
    tmp_path, monorepo, ci: bool
) -> None:
    """In CI the plans are made at the same time (ADR-0062)."""
    settings = dataclasses.replace(load_settings(ROOT), cwd=ROOT, runs_dir=tmp_path / "runs", ci=ci)
    run = Gate(settings, monorepo, "main", "change", config_from_base=True).run()
    r = run.result
    assert [p.name for p in r.projects] == ["app", "data (prod)", "network"], run.comment
    assert not any(p.reason for p in r.projects)
    assert [run.comment.count(f"\n### `{p.name}`") for p in r.projects] == [1, 1, 1]
    rows = {p.project: p for p in r.projections}
    # the workspace and its variable file: 4 to 3. With another workspace it would be 1 to 1.
    data, app = rows["data (prod)"], rows["app"]
    assert data.kg_co2e_yr_after / data.kg_co2e_yr_before == pytest.approx(3 / 4)
    assert app.kg_co2e_yr_after / app.kg_co2e_yr_before == pytest.approx(3)
    assert app.address == data.address == "module.web.aws_autoscaling_group.web"
    assert r.net_kg_co2e_yr == pytest.approx(
        sum(p.kg_co2e_yr_after - p.kg_co2e_yr_before for p in r.projections)
    )
    ev, _, _ = load_evaluation(run.run_dir / "evaluation.json")
    assert ev.result == r


# ---- suggestions on code that people wrote (ADR-0040) ----

WRITTEN = {
    "providers.tf": PROVIDER % '"eu-west-1"',
    # Not formatted, with comments, a heredoc and Windows line endings, in a file of its own.
    "template.tf": """locals { env = "staging" }
resource "aws_launch_template" "fleet" {
    name_prefix = "web-${local.env}-" # instance_type = "no"
    image_id = var.ami_x86_64
    instance_type =   "m5.xlarge"  # chosen in 2021
    user_data = base64encode(<<-EOT
      instance_type = "nor this"
    EOT
    )
}
variable "ami_x86_64" { default = "ami-0synthetic" }
variable "ami_arm64"  { default = "ami-1synthetic" }
""".replace("\n", "\r\n"),
    "group.tf": """resource "aws_autoscaling_group" "web" {
  min_size           = 1
  max_size           = 20
  desired_capacity   = %d
  availability_zones = ["eu-west-1a"]
  launch_template {
    id      = aws_launch_template.fleet.id
    version = aws_launch_template.fleet.latest_version
  }
  tag {
    key                 = "Environment"
    value               = "staging"
    propagate_at_launch = true
  }
  tag {
    key                 = "Owner"
    value               = "web"
    propagate_at_launch = true
  }
}
""",
}
OVERRIDE = 'resource "aws_launch_template" "fleet" {\n  instance_type = "m5.xlarge"\n}\n'


JSON_OVERRIDE = '{"resource": {"aws_launch_template": {"fleet": {"image_id": "ami-0synthetic"}}}}'
OF_INSTANCES = (
    '\n  tag_specifications {\n    resource_type = "instance"\n    tags = { %s }\n  }\n}\n'
)
NO_EDIT_OF_THE_TEMPLATE = {
    "an override file": {"size_override.tf": OVERRIDE},
    "an override file in JSON": {"image_override.tf.json": JSON_OVERRIDE},
    "a protected template": {"template.tf": '\n  tags = { Criticality = "prod-critical" }\n}\n'},
    "an ignored template": {"template.tf": '\n  tags = { EmissionGate = "ignore" }\n}\n'},
    "protected instances": {"template.tf": OF_INSTANCES % 'Role = "DR"'},
}


def _two_sizes(repo: Path, files: dict[str, str]) -> None:
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "gate-test")
    _git(repo, "config", "core.autocrlf", "false")
    for size, branch in ((2, "main"), (8, "change")):
        _git(repo, "checkout", "-q", "-B", branch)
        for name, text in files.items():
            text = text % size if name == "group.tf" else text
            (repo / name).write_text(text, encoding="utf-8", newline="")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", branch)


@pytest.mark.parametrize("extra", [None, *NO_EDIT_OF_THE_TEMPLATE])
def test_suggestions_on_code_that_people_wrote(tmp_path, extra: str | None) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    files = dict(WRITTEN)
    for name, text in (NO_EDIT_OF_THE_TEMPLATE[extra] if extra else {}).items():
        if name in files:  # in the launch template, before its last brace
            text = files[name].replace("\r\n}\r\nvariable", text.rstrip() + "\nvariable", 1)
            assert text != files[name]
        files[name] = text
    _two_sizes(repo, files)
    settings = dataclasses.replace(load_settings(ROOT), cwd=ROOT, runs_dir=tmp_path / "runs")
    run = Gate(settings, repo, "main", "change").run()
    found = {s.template: s for s in run.result.suggestions}
    assert run.result.status in ("pass", "warn", "ack_required"), run.comment
    if extra:  # it may not be edited, or an edit of template.tf would not have the effect
        protected = "override" not in extra  # and so is what the group starts
        assert set(found) == (set() if protected else {"schedule"}), run.comment
        assert ("policy limits the suggestions" in run.comment) == protected
        return
    assert set(found) == {"schedule", "graviton"}, run.comment
    diff = found["graviton"].diff
    assert "a/template.tf" in diff and "\r" not in diff
    changed = [ln for ln in diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    assert changed == [
        "-    image_id = var.ami_x86_64",
        '-    instance_type =   "m5.xlarge"  # chosen in 2021',
        "+    image_id = var.ami_arm64",
        '+    instance_type =   "m7g.xlarge"  # chosen in 2021',
    ]
    assert "a/group.tf" in found["schedule"].diff and "provider" not in found["schedule"].diff


@pytest.mark.parametrize("known", [True, False])
def test_a_region_need_not_have_a_default_time_zone(tmp_path, monkeypatch, known: bool) -> None:
    """Without one a schedule cannot be suggested, and nothing else changes."""
    if not known:
        monkeypatch.delitem(regions.REGION_TIME_ZONES, "sa-east-1")
    repo = tmp_path / "repo"
    repo.mkdir()
    _two_sizes(repo, {n: t.replace("eu-west-1", "sa-east-1") for n, t in WRITTEN.items()})
    settings = dataclasses.replace(
        load_settings(ROOT), cwd=ROOT, data_dir=tmp_path / "none", runs_dir=tmp_path / "runs"
    )
    run = Gate(settings, repo, "main", "change").run()
    assert run.result.status != "not_evaluated", run.comment
    assert [p.quantified for p in run.result.projections] == [True]
    schedule = {"schedule"} if known else set()
    assert {s.template for s in run.result.suggestions} == {"graviton"} | schedule
