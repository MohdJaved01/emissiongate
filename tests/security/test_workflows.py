"""E1/E7 reference workflows: least privilege, token never next to planning, actions pinned by SHA.

Static checks over the YAML; `zizmor` and `actionlint` run on top of them in CI (workflow-lint).
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ESTATE = ROOT / "estate-repo" / ".github" / "workflows"
EVALUATE = ESTATE / "emissiongate-gate.yml"
PUBLISH = ESTATE / "emissiongate-publish.yml"
EXAMPLES = ROOT / "examples" / "workflows"
REPOSITORIES = sorted((ROOT / "examples" / "repositories").glob("*/repository/.github/workflows"))
ALL = [
    p
    for d in (ROOT / ".github" / "workflows", ESTATE, EXAMPLES, *REPOSITORIES)
    for p in sorted(d.glob("*.yml"))
]
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _on(wf: dict) -> dict:
    on = wf.get("on", wf.get(True))  # YAML 1.1 reads a bare `on` key as True
    return on if isinstance(on, dict) else {k: None for k in ([on] if isinstance(on, str) else on)}


def _steps(wf: dict) -> list[dict]:
    return [s for job in wf["jobs"].values() for s in job.get("steps", [])]


@pytest.mark.parametrize("path", ALL, ids=lambda p: f"{p.parent.parent.name}-{p.name}")
def test_every_action_is_pinned_by_full_sha(path: Path) -> None:
    for step in _steps(_load(path)):
        if step.get("uses") == "./" and path.name == "ci.yml":
            continue  # CI tests this repository's own Action, at the commit it checked out
        if "uses" in step:
            assert PINNED.match(step["uses"]), f"{path.name}: {step['uses']} is not pinned by SHA"


@pytest.mark.parametrize("path", ALL, ids=lambda p: f"{p.parent.parent.name}-{p.name}")
def test_no_pull_request_target(path: Path) -> None:
    assert "pull_request_target" not in _on(_load(path))


@pytest.mark.parametrize(
    "path", sorted(ESTATE.glob("*.yml")), ids=lambda p: f"{p.parent.parent.name}-{p.name}"
)
def test_estate_workflows_grant_nothing_by_default(path: Path) -> None:
    wf = _load(path)
    assert wf["permissions"] == {}
    for step in _steps(wf):
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False


def test_evaluate_job_has_no_token_and_cannot_write() -> None:
    wf = _load(EVALUATE)
    assert set(_on(wf)) == {"pull_request", "pull_request_review"}
    (job,) = wf["jobs"].values()
    assert job["permissions"] == {"contents": "read"}
    text = EVALUATE.read_text(encoding="utf-8")
    assert "github.token" not in text and "secrets." not in text and "GITHUB_TOKEN:" not in text
    runs = " ".join(s.get("run", "") for s in _steps(wf))
    assert "emissiongate gate --ci" in runs and "--post" not in runs


def test_publish_job_never_runs_pull_request_code() -> None:
    wf = _load(PUBLISH)
    assert set(_on(wf)) == {"workflow_run"}
    assert _on(wf)["workflow_run"]["workflows"] == [_load(EVALUATE)["name"]]
    (job,) = wf["jobs"].values()
    # Only the default branch's evaluate workflow at its own path may trigger a publish.
    assert (
        "github.event.workflow_run.path == '.github/workflows/emissiongate-gate.yml'" in job["if"]
    )
    assert job["permissions"] == {
        "actions": "read",
        "checks": "write",
        "pull-requests": "write",
        "issues": "read",
        "contents": "read",
    }
    for step in _steps(wf):
        ref = str((step.get("with") or {}).get("ref", ""))
        assert "head" not in ref and "pull" not in ref, f"publish checks out {ref!r}"
        run = step.get("run", "")
        assert "tofu" not in run and "emissiongate gate " not in run
    runs = " ".join(s.get("run", "") for s in _steps(wf))
    assert re.findall(r"\s-e (\S+)", runs) == ["engine"]  # the only code it installs
    assert "emissiongate gate-publish" in runs
    assert '--head-sha "$HEAD_SHA"' in runs
    env = next(s["env"] for s in _steps(wf) if "gate-publish" in s.get("run", ""))
    assert env["HEAD_SHA"] == "${{ github.event.workflow_run.head_sha }}"


def test_evaluate_plans_only_inside_the_sandbox() -> None:
    # ADR-0025: the step that plans PR code has no network and no privileges, and it may write
    # only the runs directory, not the checkout
    runs = [s.get("run", "") for s in _steps(_load(EVALUATE))]
    (gate,) = [r for r in runs if "emissiongate gate" in r]
    sandbox, _, command = gate.partition(" -- ")
    assert sandbox.startswith("engine/scripts/sandbox.sh ")
    assert command.lstrip().startswith("emissiongate gate --ci")
    writes = re.findall(r"--write (\S+)", sandbox)
    assert writes == ['"$EG_RUNS_DIR"'], writes  # never the checkout or the engine
    # the runner user uploads only what collect.sh copied: no links the sandbox could plant
    wf = _load(EVALUATE)
    upload = next(s for s in _steps(wf) if s.get("uses", "").startswith("actions/upload-artifact"))
    assert upload["with"]["path"] == "${{ runner.temp }}/eg-upload/"
    assert any('collect.sh "$EG_RUNS_DIR"' in s.get("run", "") for s in _steps(wf))


def test_ci_runs_the_tests_inside_the_sandbox() -> None:
    runs = [s.get("run", "") for s in _steps(_load(ROOT / ".github" / "workflows" / "ci.yml"))]
    (test,) = [r for r in runs if "make test" in r]
    assert test.startswith("scripts/sandbox.sh --read . ")
    assert "--write . " not in test  # only the generated directories, not the checkout
    assert any("scripts/check_sandbox.py" in r and "sandbox.sh" in r for r in runs)


def test_the_tests_fail_below_the_coverage_that_was_decided() -> None:
    """ADR-0021 set the floor, but at first nothing enforced it."""
    decided = (ROOT / "docs" / "adr" / "0021-support-matrix-and-compatibility.md").read_text(
        "utf-8"
    )
    (floor,) = re.findall(r"Test coverage floor enforced in CI \| (\d+)% line coverage", decided)
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["coverage"]
    assert config["report"]["fail_under"] >= int(floor)
    assert config["run"]["source_pkgs"] == ["emissiongate"]  # all of it, also what no test imports
    assert not {"omit", "exclude_also", "exclude_lines"} & {*config["run"], *config["report"]}
    make = (ROOT / "Makefile").read_text("utf-8")
    (test,) = re.findall(r"^test:\n\t(.+)$", make, re.M)
    assert test.endswith(".venv/bin/pytest --cov") and "no-cov" not in test


def test_isolation_is_proved_before_untrusted_code_runs() -> None:
    """check_sandbox.py runs inside the sandbox, with canaries, before the gate (reference workflow)
    and before the tests (CI). CI also runs it outside the sandbox, where it must report failure."""
    ci = [s.get("run", "") for s in _steps(_load(ROOT / ".github" / "workflows" / "ci.yml"))]
    evaluate = [s.get("run", "") for s in _steps(_load(EVALUATE))]
    for runs, work in ((ci, "make test"), (evaluate, "emissiongate gate --ci")):
        proof = [
            i
            for i, r in enumerate(runs)
            if "sandbox.sh --read" in r and "check_sandbox.py" in r and "eg-canary" in r
        ]
        (first,) = [i for i, r in enumerate(runs) if work in r]
        assert len(proof) == 1 and proof[0] < first, work
    (control,) = [r for r in ci if "--negative-control" in r]
    assert control.startswith("python3 scripts/check_sandbox.py") and "sandbox.sh" not in control
    for wf in (_load(EVALUATE), _load(ROOT / ".github" / "workflows" / "ci.yml")):
        for step in _steps(wf):  # a failed proof must stop the job
            if "check_sandbox.py" in step.get("run", ""):
                assert "continue-on-error" not in step and "if" not in step
                assert "||" not in step["run"] and "set +e" not in step["run"]
        assert not any("continue-on-error" in job for job in wf["jobs"].values())
    assert any("pgrep" in r and "exit 1" in r for r in ci)  # no process outlives the sandbox


def test_sandbox_script_drops_groups_privileges_and_network() -> None:
    script = (ROOT / "scripts" / "sandbox.sh").read_text(encoding="utf-8")
    text = "\n".join(ln for ln in script.splitlines() if not ln.lstrip().startswith("#"))
    flags = ("--unshare-net", "--unshare-pid", "--tmpfs /run", "--tmpfs /home", "--clear-groups")
    flags += ("--die-with-parent", "--disable-userns")
    for needed in (*flags, "--no-new-privs", "--unshare-user", "env -i"):
        assert needed in text, needed


def test_zizmor_suppressions_are_the_reviewed_ones() -> None:
    # A new `zizmor: ignore` needs a reason next to it and a change here, reviewed like code.
    found = {
        (path.name, rule)
        for path in ALL
        for rule in re.findall(r"zizmor: ignore\[([a-z-]+)\]", path.read_text(encoding="utf-8"))
    }
    assert found == {
        ("emissiongate-publish.yml", "dangerous-triggers"),
        ("emissiongate-evidence.yml", "dangerous-triggers"),
        ("ci.yml", "self-repository"),
    }, found


def test_both_steps_declare_the_same_data_origin() -> None:
    """Invariant 12: publish states its own setting, so the two workflows must agree."""
    found = [
        re.findall(r"EG_DATA_ORIGIN: (\w+)", path.read_text(encoding="utf-8"))
        for path in (EVALUATE, PUBLISH)
    ]
    assert found == [["synthetic"], ["synthetic"]]


def test_the_example_workflows_match_the_reference_ones() -> None:
    """The Action's examples must trigger on, wait for and permit exactly what the copied workflows
    do. A missing `name` or `labeled` type fails silently: no check, or a stale acceptance."""
    for name in ("emissiongate-gate.yml", "emissiongate-publish.yml"):
        ours, theirs = _load(EXAMPLES / name), _load(ESTATE / name)
        assert ours["name"] == theirs["name"] == name.removesuffix(".yml")
        assert ours["permissions"] == {} and ours["concurrency"] == theirs["concurrency"]
        (job,), (reference,) = ours["jobs"].values(), theirs["jobs"].values()
        assert job["permissions"] == reference["permissions"]
        assert job.get("if") == reference.get("if") and job["timeout-minutes"]
        want, got = _on(theirs), _on(ours)
        assert set(got) == set(want)
        for event, settings in want.items():
            for key, value in settings.items():
                assert set(got[event][key]) >= set(value), f"{name}: {event}.{key}"
    assert _on(_load(EXAMPLES / "emissiongate-publish.yml"))["workflow_run"]["workflows"] == [
        _load(EXAMPLES / "emissiongate-gate.yml")["name"]
    ]


def test_the_example_workflows_use_the_action_as_it_expects() -> None:
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    required = {k for k, v in action["inputs"].items() if v.get("required")}
    used = {}
    pins: set[tuple[str, str]] = set()
    for path in sorted(EXAMPLES.glob("*.yml")):
        pins |= set(
            re.findall(r"emissiongate@([0-9a-f]{40}) # (v\d+\.\d+\.\d+)\n", path.read_text())
        )
        for job in _load(path)["jobs"].values():
            sources = [s["with"] for s in job["steps"] if "path" in s.get("with", {})]
            for step in job["steps"]:
                if not step.get("uses", "").startswith("MohdJaved01/emissiongate@"):
                    if step.get("uses", "").startswith("actions/checkout@"):
                        assert step["with"]["persist-credentials"] is False
                    continue
                assert required <= set(step["with"]) <= set(action["inputs"])
                assert step["with"]["path"] in {s["path"] for s in sources if s is not step["with"]}
                used[step["with"]["command"]] = step["with"]
    assert set(used) == {"evaluate", "publish", "evidence", "queries", "sweep", "deliver"}
    assert len(pins) == 1  # evaluate and publish must be the same release, by its full SHA
    assert {k for k, v in used.items() if "github-token" in v} == {"publish", "deliver"}


def test_the_sweep_example_writes_only_after_an_approval() -> None:
    """The job with the cloud role has no right to write, and the one that writes has no role."""
    example = _load(EXAMPLES / "emissiongate-sweep.yml")
    assert example["permissions"] == {} and set(_on(example)) == {"schedule", "workflow_dispatch"}
    read, write = example["jobs"]["sweep"], example["jobs"]["deliver"]
    assert read["permissions"] == {"contents": "read", "id-token": "write"}
    assert "environment" not in read and "secrets." not in str(read)
    assert not [s for s in read["steps"] if "upload" in s.get("uses", "")]  # the plan has secrets
    assert write["permissions"] == {"contents": "read"} and write["needs"] == "sweep"
    app, *_, deliver = write["steps"]
    assert {k for k, v in app["with"].items() if v == "write"} == {
        "permission-contents",
        "permission-pull-requests",
    }
    assert deliver["with"]["environment"] == write["environment"]
    assert "github.token" not in str(write) and "aws" not in str(write).lower()


def test_the_example_role_can_change_nothing() -> None:
    text = (ROOT / "examples" / "aws" / "sweep-role.tf").read_text(encoding="utf-8")
    actions = {
        a for found in re.findall(r"actions\s*=\s*\[(.*?)\]", text) for a in found.split(", ")
    }
    assert actions == {
        '"sts:AssumeRoleWithWebIdentity"',
        '"s3:GetObject"',
        '"s3:ListBucket"',
        '"cloudwatch:GetMetricData"',
        '"kms:Decrypt"',
    }
    assert "managed_policy" not in text and "policy_attachment" not in text
    assert text.count('test     = "StringEquals"') == text.count("condition {") == 3


def test_the_plan_json_example_keeps_the_plan_on_the_runner() -> None:
    """It replaces the sandbox example, so publish must recognise it. Its plan holds secrets, and
    its planning runs the pull request's code with credentials: never for a fork."""
    sandbox = _load(EXAMPLES / "emissiongate-gate.yml")
    example = _load(EXAMPLES / "emissiongate-gate.plan-json.yml")
    for key in ("name", "permissions", "concurrency"):
        assert example[key] == sandbox[key]
    assert _on(example) == _on(sandbox)
    (job,) = example["jobs"].values()
    assert job["if"] == "github.event.pull_request.head.repo.full_name == github.repository"
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    steps = job["steps"]
    assert not [s for s in steps if "upload" in s.get("uses", "")]
    (plan,) = [s["run"] for s in steps if "run" in s]
    assert plan.count('"$RUNNER_TEMP/') == plan.count("plan.") == 3 and "secrets." not in str(
        example
    )
    assert steps[-1]["with"]["plan-json"] == "${{ runner.temp }}/plan.json"


def test_the_evidence_example_signs_only_what_was_checked() -> None:
    """The job with a cloud credential has no way to write to the repository and runs nothing from a
    pull request; a run whose check failed is kept too."""
    example, publish = (_load(EXAMPLES / f"emissiongate-{x}.yml") for x in ("evidence", "publish"))
    assert _on(example) == {
        "workflow_run": {"workflows": [publish["name"]], "types": ["completed"]}
    }
    assert example["permissions"] == {}
    (job,) = example["jobs"].values()
    assert job["permissions"] == {
        "actions": "read",
        "id-token": "write",
        "attestations": "write",
    }
    assert ".github/workflows/emissiongate-publish.yml" in job["if"] and "success" not in job["if"]
    download, check, sign, role, store = job["steps"]
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    upload = action["runs"]["steps"][-1]["with"]
    assert "'publish-{0}'" in upload["name"]
    assert download["with"]["pattern"] == "emissiongate-publish-*"
    assert check["with"]["command"] == "evidence" and "github-token" not in check["with"]
    checked = "${{ steps.evidence.outputs.evidence-path }}"
    assert sign["uses"].startswith("actions/attest@")
    assert sign["with"] == {"subject-path": f"{checked}/*/evidence.json"}
    assert "github.token" not in str([check, sign, role, store])
    assert store["env"]["EVIDENCE"] == checked and "${{" not in store["run"]


def test_ci_lints_every_workflow_it_ships() -> None:
    """zizmor skips directories other than `.github/workflows`, so CI names the examples."""
    lint = _load(ROOT / ".github" / "workflows" / "ci.yml")["jobs"]["workflow-lint"]["steps"]
    (actionlint,) = [s["run"] for s in lint if '/actionlint"' in s.get("run", "")]
    (zizmor,) = [s["run"] for s in lint if s.get("run", "").startswith("zizmor ")]
    for run in (actionlint, zizmor):
        assert "examples/workflows/*.yml" in run and "estate-repo/.github/workflows" in run
        assert "examples/repositories/*/repository/.github/workflows" in run
    assert "action.yml" in zizmor


def test_the_pilot_guide_takes_only_what_publish_made() -> None:
    """An artefact's name proves nothing: a pull request's own workflow can use ours (B7.10)."""
    page = (ROOT / "docs" / "PILOT.md").read_text(encoding="utf-8")
    assert "/actions/workflows/emissiongate-publish.yml/runs?event=workflow_run&" in page
    assert "/actions/artifacts" not in page
