"""The GitHub Action keeps the token and the pull request's code apart (ADR-0030, THREAT_MODEL B5).

Static checks. CI runs `evaluate` as a customer would, and probes the publish network on a runner.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.contracts import GateResult

ROOT = Path(__file__).resolve().parents[2]
ACTION = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
SCRIPT = (ROOT / "scripts" / "action.sh").read_text(encoding="utf-8")
CODE = "\n".join(ln for ln in SCRIPT.splitlines() if not ln.lstrip().startswith("#"))
SHA = "a" * 40


def _function(name: str) -> str:
    return re.search(rf"^{name}\(\) \{{.*?^\}}", CODE, re.M | re.S).group(0)  # type: ignore[union-attr]


def _run(command: str, tmp: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """action.sh with a `docker` that records its arguments instead of running anything."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    for tool in ("docker", "sudo"):
        stub = bin_dir / tool
        extra = 'eval "${CONTAINER:-}"\n' if tool == "docker" else ""
        stub.write_text(f'#!/usr/bin/env bash\necho "{tool} $*" >> "$CALLS"\n{extra}', newline="\n")
        stub.chmod(0o755)
    # api.github.com gives a dead address first. `timeout` runs only the reachability check.
    for tool, body in {
        "getent": 'echo "getent $*" >> "$CALLS"\n'
        'n=$(cat "$COUNT" 2>/dev/null || echo 0); echo $((n + 1)) > "$COUNT"\n'
        '[ -z "${PROXY:-}" ] || { echo "127.0.0.2 STREAM"; exit 0; }\n'
        '[ "$n" = 0 ] && echo "192.0.2.1 STREAM" || echo "192.0.2.2 STREAM"',
        "resolvectl": 'echo "resolvectl $*" >> "$CALLS"\n'
        'echo "api.github.com: 192.0.2.2    -- link: eth0"',
        "timeout": '[[ "$*" == *"/192.0.2.2/443"* || "$*" == *"/127.0.0.1/"* ]]',
        "sleep": ":",
    }.items():
        (bin_dir / tool).write_text(f"#!/usr/bin/env bash\n{body}\n", newline="\n")
        (bin_dir / tool).chmod(0o755)
    base = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
    base |= {
        "RUNNER_TEMP": tmp.as_posix(),
        "CALLS": (tmp / "calls").as_posix(),
        "COUNT": (tmp / "count").as_posix(),
        "GITHUB_REPOSITORY": "o/r",
        "IMAGE": f"ghcr.io/o/r@sha256:{'0' * 64}",
        "BASE_SHA": SHA,
        "HEAD_SHA": SHA,
        "PR_NUMBER": "7",
        "BASE_BRANCH": "main",
        "EG_DATA_ORIGIN": "customer",
        "RESTRICT_EGRESS": "false",
        "REPORT": "both",
        "TARGET": (tmp / "estate").as_posix(),
    }
    (tmp / "estate" / ".git").mkdir(parents=True, exist_ok=True)
    origin = env.pop("ORIGIN", "https://github.com/o/r")
    config = f'[remote "origin"]\n\turl = {origin}\n' + env.pop("SETUP", "") + "\n"
    (tmp / "estate" / ".git" / "config").write_text(config, encoding="utf-8")
    path = f'export PATH="$(cd "{bin_dir.as_posix()}" && pwd):$PATH"; '
    script = (ROOT / "scripts" / "action.sh").as_posix()
    return subprocess.run(
        ["bash", "-c", f'{path} bash "{script}" {command}'],
        env=base | env,
        capture_output=True,
        text=True,
        check=False,
    )


def _calls(tmp: Path) -> list[str]:
    path = tmp / "calls"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_evaluate_gets_no_token_and_no_network(tmp_path: Path) -> None:
    assert _run("evaluate", tmp_path).returncode == 0
    (gate,) = [c for c in _calls(tmp_path) if " gate --ci " in c]
    assert "--network none" in gate and "GITHUB_TOKEN" not in gate
    for flag in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges"):
        assert flag in gate
    mounts = re.findall(r"-v \S*?(:/\w+(?::ro)?)(?= )", gate)
    assert mounts == [":/estate:ro", ":/work"] and "--config-from-base" in gate


def test_the_target_is_the_branch_in_the_checkout(tmp_path: Path) -> None:
    """The event's base commit can be an old one. An old base hides an increase (B1.10)."""
    assert _run("evaluate", tmp_path, BASE_SHA="", INTO="release/1").returncode == 0
    (gate,) = [c for c in _calls(tmp_path) if " gate --ci " in c]
    assert f" --base refs/remotes/origin/release/1 --head {SHA} " in gate
    inputs = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))["inputs"]
    assert inputs["base-sha"]["default"] == ""


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://github.com/o/r", True),
        ("https://github.com/O/R.git", True),
        ("git@github.com:o/r.git", True),
        ("https://github.com/fork/r", False),
        ("https://example.invalid/github.com/o/r", False),
        ("https://github.com/fork/r\n\turl = https://github.com/o/r", False),
        ("", False),
    ],
)
def test_a_checkout_of_a_fork_is_refused(tmp_path: Path, url: str, ok: bool) -> None:
    """Its `origin/main` is the fork's, and could already have the increase."""
    proc = _run("evaluate", tmp_path, BASE_SHA="", INTO="main", ORIGIN=url)
    assert (proc.returncode == 0) is ok, proc.stderr
    assert ok or "not of a fork" in proc.stderr


KEY = "a key for a test, 32 characters or more"


def _published(tmp: Path, *runs: str) -> Path:
    """What the artefact of publish looks like once downloaded."""
    for run in runs:
        (tmp / "published" / run).mkdir(parents=True)
        (tmp / "published" / run / "evidence.json").write_text("{}", encoding="utf-8")
    return tmp / "published"


def test_evidence_is_checked_without_a_token_or_a_network(tmp_path: Path) -> None:
    published = _published(tmp_path, "gate-publish-1")
    proc = _run("evidence", tmp_path, TARGET=published.as_posix())
    assert proc.returncode == 0, proc.stderr
    (run,) = [c for c in _calls(tmp_path) if "docker run" in c]
    assert run.endswith(" evidence verify /in/gate-publish-1")
    assert "--network none" in run and "TOKEN" not in run and ":/in:ro " in run
    assert (tmp_path / "emissiongate/evidence/gate-publish-1/evidence.json").is_file()


def test_evidence_that_was_changed_is_not_handed_on(tmp_path: Path) -> None:
    published = _published(tmp_path, "gate-publish-1")
    proc = _run("evidence", tmp_path, TARGET=published.as_posix(), CONTAINER="exit 1")
    assert proc.returncode == 1 and "not as it was written" in proc.stderr
    assert not list((tmp_path / "emissiongate" / "evidence").iterdir())


def test_the_copy_without_names_replaces_the_original(tmp_path: Path) -> None:
    """With a key, only the copy is handed on, and the key is never on a command line."""
    published = _published(tmp_path, "gate-publish-1")
    made = '"$RUNNER_TEMP/emissiongate/out/runs/gate-publish-1"'
    writes = f"mkdir -p {made}; echo copy > {made}/evidence.json"
    env = {"TARGET": published.as_posix(), "EG_PSEUDONYM_KEY": KEY, "CONTAINER": writes}
    proc = _run("evidence", tmp_path, **env)
    assert proc.returncode == 0, proc.stderr
    check, copy = [c for c in _calls(tmp_path) if "docker run" in c]
    assert " evidence verify " in check and "-e EG_PSEUDONYM_KEY emissiongate" not in check
    assert " evidence pseudonymise /in/gate-publish-1 --out /work/runs/gate-publish-1" in copy
    assert "-e EG_PSEUDONYM_KEY " in copy and "--network none" in copy
    assert KEY not in "".join(_calls(tmp_path)) + proc.stdout + proc.stderr
    handed_on = tmp_path / "emissiongate" / "evidence" / "gate-publish-1" / "evidence.json"
    assert handed_on.read_text(encoding="utf-8") == "copy\n"


def test_only_the_run_that_was_checked_is_handed_on(tmp_path: Path) -> None:
    published = _published(tmp_path, "gate-publish-1")
    (published / "stray").mkdir()
    (published / "stray" / "evil.json").write_text("{}", encoding="utf-8")
    (published / "top.txt").write_text("x", encoding="utf-8")
    assert _run("evidence", tmp_path, TARGET=published.as_posix()).returncode == 0
    given = tmp_path / "emissiongate" / "evidence"
    assert [p.name for p in given.iterdir()] == ["gate-publish-1"]


@pytest.mark.parametrize("runs", [(), ("a", "b"), ("a b",)])
def test_evidence_wants_one_run_with_a_plain_name(tmp_path: Path, runs: tuple[str, ...]) -> None:
    (tmp_path / "published").mkdir()
    published = _published(tmp_path, *runs)
    proc = _run("evidence", tmp_path, TARGET=published.as_posix())
    assert proc.returncode == 1 and "::error" in proc.stderr and _calls(tmp_path) == []


def test_evidence_never_empties_what_it_reads(tmp_path: Path) -> None:
    """The directory that the Action hands on is made fresh each time."""
    own = tmp_path / "emissiongate" / "evidence"
    (own / "gate-1").mkdir(parents=True)
    (own / "gate-1" / "evidence.json").write_text("{}", encoding="utf-8")
    proc = _run("evidence", tmp_path, TARGET=own.as_posix())
    assert proc.returncode == 1 and "must be a copy" in proc.stderr
    assert (own / "gate-1" / "evidence.json").is_file() and _calls(tmp_path) == []


def test_every_run_records_the_image_it_ran_in(tmp_path: Path) -> None:
    for command, env in {"evaluate": {}, "publish": {"GITHUB_TOKEN": "x"}}.items():
        (tmp_path / command).mkdir()
        assert _run(command, tmp_path / command, **env).returncode == 0
        (gate,) = [c for c in _calls(tmp_path / command) if re.search(r" gate(-publish)? --", c)]
        assert f"-e EG_IMAGE=ghcr.io/o/r@sha256:{'0' * 64} " in gate


HOSTILE = "echo '::set-output name=evidence-path::/etc'; echo '::error::x' >&2; "


@pytest.mark.parametrize("code", [0, 3])
@pytest.mark.parametrize("command", ["evaluate", "publish"])
def test_a_container_cannot_issue_workflow_commands(tmp_path: Path, command, code) -> None:
    """The runner obeys `::set-output::` in a step's log. Everything a container prints must sit
    between `::stop-commands::TOKEN` and `::TOKEN::`, also when it fails."""
    env = {"CONTAINER": f"{HOSTILE} exit {code}"} | (
        {"GITHUB_TOKEN": "x"} if command == "publish" else {}
    )
    proc = _run(command, tmp_path, **env)
    assert proc.returncode == code, proc.stderr
    lines = proc.stdout.splitlines()
    (start,) = [i for i, ln in enumerate(lines) if ln.startswith("::stop-commands::")]
    token = lines[start].split("::")[2]
    assert re.fullmatch(r"[0-9a-f]{32}", token)
    end = lines.index(f"::{token}::")
    said = [i for i, ln in enumerate(lines) if ln.startswith("::set-output")]
    assert said and all(start < i < end for i in said)


def test_every_container_that_can_print_is_silenced() -> None:
    runs = [ln.strip() for ln in CODE.replace("\\\n", " ").splitlines() if "docker run" in ln]
    loud = [ln for ln in runs if not ln.startswith("said docker run")]
    assert len(runs) == 11 and len(loud) == 3
    assert any("gate-outputs" in ln and "2> /dev/null" in ln and "| grep -xE" in ln for ln in loud)
    assert any("--detach" in ln and "> /dev/null" in ln for ln in loud)  # the listener
    assert any("--entrypoint python" in ln and " -c '" in ln for ln in loud)  # our own probe


def test_the_upload_path_is_fixed_before_any_container_runs() -> None:
    steps = ACTION["runs"]["steps"]
    assert steps[0]["id"] == "paths" and "docker" not in steps[0]["run"]
    fixed = "${{ steps.paths.outputs.evidence }}"
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact"))
    assert upload["with"]["path"] == fixed
    assert ACTION["outputs"]["evidence-path"]["value"] == fixed
    assert "evidence-path" not in CODE and 'evidence="$work/evidence"' in CODE
    assert steps[0]["run"].count("$RUNNER_TEMP/emissiongate/evidence") == 1
    # and it is empty if collect.sh refuses
    for name in ("evaluate", "publish", "evidence", "sweep", "deliver"):
        body = _function(name)
        assert body.index('fresh "$evidence"') < body.index("said docker run")


@pytest.mark.parametrize(
    "line",
    [
        "\textraheader = AUTHORIZATION: basic eA==",
        "\turl = https://x-access-token:ghs_x@github.com/o/r",
    ],
)
def test_evaluate_refuses_a_checkout_that_holds_a_token(tmp_path: Path, line: str) -> None:
    proc = _run("evaluate", tmp_path, SETUP=line)
    assert proc.returncode == 1 and "persist-credentials" in proc.stderr
    assert not [c for c in _calls(tmp_path) if "docker run" in c]


@pytest.mark.parametrize("name", ["GITHUB_TOKEN", "EG_MEMBERS_TOKEN"])
def test_evaluate_refuses_a_token(tmp_path: Path, name: str) -> None:
    proc = _run("evaluate", tmp_path, **{name: "x"})
    assert proc.returncode == 1 and "must not be given a token" in proc.stderr
    assert _calls(tmp_path) == []


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BASE_SHA", "main"),
        ("BASE_SHA", ""),
        ("HEAD_SHA", ""),
        ("PR_NUMBER", "7; id"),
        ("PR_NUMBER", ""),
        ("EG_DATA_ORIGIN", ""),
        ("EG_DATA_ORIGIN", "real"),
        ("IMAGE", "ghcr.io/o/r:latest"),
    ],
)
def test_evaluate_refuses_bad_settings(tmp_path: Path, name: str, value: str) -> None:
    assert _run("evaluate", tmp_path, **{name: value}).returncode == 1
    assert not [c for c in _calls(tmp_path) if "docker run" in c]


def test_telemetry_is_mounted_read_only(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    ok = _run("evaluate", tmp_path, TELEMETRY=(tmp_path / "data").as_posix())
    assert ok.returncode == 0, ok.stderr
    assert "/data:ro -e EG_DATA_DIR=/data" in " ".join(_calls(tmp_path))


def test_telemetry_inside_the_checkout_is_refused(tmp_path: Path) -> None:
    proc = _run("evaluate", tmp_path, TELEMETRY=(tmp_path / "estate" / ".git").as_posix())
    assert proc.returncode == 1 and "outside the pull request" in proc.stderr


@pytest.mark.parametrize(
    "names", [["plan-json"], ["base-plan", "head-plan"]], ids=["one plan", "two plans"]
)
def test_plans_are_mounted_read_only_and_never_copied(tmp_path: Path, names: list[str]) -> None:
    env = {}
    for name in names:
        (tmp_path / f"my {name}").write_text("{}", encoding="utf-8")
        env[name.upper().replace("-", "_")] = (tmp_path / f"my {name}").as_posix()
    proc = _run("evaluate", tmp_path, **env)
    assert proc.returncode == 0, proc.stderr
    (gate,) = [c for c in _calls(tmp_path) if " gate --ci " in c]
    for name in names:
        assert f"/my {name},dst=/plans/{name}.json,readonly " in gate
        assert f"--{name} /plans/{name}.json" in gate.split(" gate --ci ")[1]
    assert "--network none" in gate
    assert not list((tmp_path / "emissiongate").rglob("*plan*"))  # it holds secrets


def test_a_directory_of_plans_is_mounted_whole(tmp_path: Path) -> None:
    """One plan for each project (GATE §3c)."""
    (tmp_path / "my plans").mkdir()
    (tmp_path / "my plans" / "app.json").write_text("{}", encoding="utf-8")
    proc = _run("evaluate", tmp_path, PLAN_JSON=(tmp_path / "my plans").as_posix())
    assert proc.returncode == 0, proc.stderr
    (gate,) = [c for c in _calls(tmp_path) if " gate --ci " in c]
    assert "/my plans,dst=/plans/plan-json,readonly " in gate
    assert "--plan-json /plans/plan-json" in gate.split(" gate --ci ")[1]
    assert not list((tmp_path / "emissiongate").rglob("app.json"))


@pytest.mark.parametrize("where", ["estate", "other", "other/deep"])
def test_a_directory_of_plans_inside_a_checkout_is_refused(tmp_path: Path, where: str) -> None:
    (tmp_path / "other" / ".git").mkdir(parents=True)
    (tmp_path / where).mkdir(parents=True, exist_ok=True)
    proc = _run("evaluate", tmp_path, PLAN_JSON=(tmp_path / where).as_posix())
    assert proc.returncode == 1 and "outside any checkout" in proc.stderr
    assert not [c for c in _calls(tmp_path) if "docker run" in c]


@pytest.mark.parametrize("where", ["estate", "other/deep"])
def test_a_plan_inside_a_checkout_is_refused(tmp_path: Path, where: str) -> None:
    (tmp_path / "other" / ".git").mkdir(parents=True)
    (tmp_path / where).mkdir(parents=True, exist_ok=True)
    plan = tmp_path / where / "plan.json"
    plan.write_text("{}", encoding="utf-8")
    proc = _run("evaluate", tmp_path, PLAN_JSON=plan.as_posix())
    assert proc.returncode == 1 and "outside any checkout" in proc.stderr
    assert not [c for c in _calls(tmp_path) if "docker run" in c]


def test_a_missing_plan_stops_the_step(tmp_path: Path) -> None:
    proc = _run("evaluate", tmp_path, PLAN_JSON=(tmp_path / "none.json").as_posix())
    assert proc.returncode == 1 and "plan-json is missing" in proc.stderr


def test_publish_never_puts_the_token_on_a_command_line(tmp_path: Path) -> None:
    proc = _run(
        "publish", tmp_path, GITHUB_TOKEN="sentinel-token", EG_MEMBERS_TOKEN="sentinel-token"
    )
    calls = _calls(tmp_path)
    (run,) = [c for c in calls if " gate-publish " in c]
    assert "-e GITHUB_TOKEN -e EG_MEMBERS_TOKEN " in run and "gate --ci" not in " ".join(calls)
    assert "sentinel-token" not in " ".join(calls) + proc.stdout + proc.stderr


def test_publish_proves_the_restricted_network_before_it_uses_the_token() -> None:
    body = _function("publish")
    assert (
        body.index("restricted_network")
        < body.index('probe "$img"')
        < body.index("GITHUB_TOKEN -e")
    )
    assert ACTION["inputs"]["restrict-egress"]["default"] == "true"
    network = _function("restricted_network")
    refused = re.findall(r'^\s*rule (\S+) -i "\$BRIDGE" -j REJECT', network, re.M)
    assert refused == ["DOCKER-USER", "INPUT"]  # the world, and the runner itself
    assert "--dns 127.0.0.1" in network
    accepts = re.findall(r"^\s*rule (.*-j ACCEPT)", network, re.M)
    assert accepts == ['DOCKER-USER -i "$BRIDGE" -d "$ip" -p tcp --dport 443 -j ACCEPT']
    assert "GITHUB_TOKEN" not in _function("probe") and "trap closed EXIT" in network


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://ghe.example.com/api/v3", "ghe.example.com"),
        ("https://api.x.ghe.com", "api.x.ghe.com"),
    ],
)
def test_publish_reaches_only_the_github_the_runner_is_on(tmp_path: Path, url, host) -> None:
    _run("publish", tmp_path, GITHUB_TOKEN="x", RESTRICT_EGRESS="true", GITHUB_API_URL=url)
    (probe,) = [c for c in _calls(tmp_path) if "--entrypoint python" in c and "PORT=" in c]
    assert {c for c in _calls(tmp_path) if c.startswith("getent")} == {f"getent ahostsv4 {host}"}
    assert f"--add-host {host}:192.0.2.2" in probe and f"-e API_HOST={host}" in probe


def test_publish_does_not_go_through_a_proxy_on_the_runner(tmp_path: Path) -> None:
    """Some hosted runs resolve the API to 127.0.0.2, which no container reaches."""
    _run("publish", tmp_path, GITHUB_TOKEN="x", RESTRICT_EGRESS="true", PROXY="1")
    calls = _calls(tmp_path)
    (probe,) = [c for c in calls if "--entrypoint python" in c and "PORT=" in c]
    assert "--add-host api.github.com:192.0.2.2" in probe and "127.0.0.2" not in " ".join(calls)
    assert "resolvectl query -4 --legend=no api.github.com" in calls


@pytest.mark.parametrize(
    "url", ["http://ghe.example.com/api/v3", "https://x@evil.example", "https://a.b/api/v3?x", "x"]
)
def test_publish_refuses_an_api_address_that_is_not_githubs(tmp_path: Path, url: str) -> None:
    proc = _run("publish", tmp_path, GITHUB_TOKEN="x", GITHUB_API_URL=url)
    assert proc.returncode == 1 and "not a GitHub API address" in proc.stderr
    assert not _calls(tmp_path)


def test_publish_on_a_server_reads_a_given_evaluation_and_ca(tmp_path: Path) -> None:
    (tmp_path / "evaluated").mkdir()
    (tmp_path / "ca.pem").write_text("x", encoding="utf-8")
    env = {
        "GITHUB_API_URL": "https://ghe.example.com/api/v3",
        "EVALUATION": (tmp_path / "evaluated").as_posix(),
        "CA_BUNDLE": (tmp_path / "ca.pem").as_posix(),
        "REPORT": "comment",
    }
    _run("publish", tmp_path, GITHUB_TOKEN="x", **env)
    (run,) = [c for c in _calls(tmp_path) if " gate-publish " in c]
    assert "/evaluated:/evaluation:ro " in run and "--report comment" in run
    assert "/ca.pem:/ca.pem:ro -e SSL_CERT_FILE=/ca.pem" in run
    assert "-e GITHUB_API_URL=https://ghe.example.com/api/v3" in run


@pytest.mark.parametrize("command", ["evaluate", "publish"])
def test_the_organisations_configuration_is_mounted_read_only(tmp_path: Path, command: str) -> None:
    (tmp_path / "org").mkdir()
    (tmp_path / "org" / "config.yml").write_text("version: 1\n", encoding="utf-8")
    env = {"GITHUB_TOKEN": "x"} if command == "publish" else {}
    proc = _run(command, tmp_path, ORG_CONFIG=(tmp_path / "org").as_posix(), **env)
    assert proc.returncode == 0, proc.stderr
    assert "/org:/org:ro -e EG_ORG_CONFIG=/org " in " ".join(_calls(tmp_path))


def test_an_organisation_configuration_in_the_pull_request_is_refused(tmp_path: Path) -> None:
    planted = tmp_path / "estate" / "org"
    planted.mkdir(parents=True)
    (planted / "config.yml").write_text("version: 1\n", encoding="utf-8")
    proc = _run("evaluate", tmp_path, ORG_CONFIG=planted.as_posix())
    assert proc.returncode == 1 and "outside `path`" in proc.stderr
    assert not [c for c in _calls(tmp_path) if "docker run" in c]


def test_publish_without_the_organisations_file_still_ends_in_a_check(tmp_path: Path) -> None:
    _run("publish", tmp_path, GITHUB_TOKEN="x", ORG_CONFIG=(tmp_path / "none").as_posix())
    (run,) = [c for c in _calls(tmp_path) if " gate-publish " in c]
    assert "/no-org-config:/org:ro -e EG_ORG_CONFIG=/org " in run


def test_a_download_that_failed_still_ends_in_a_check(tmp_path: Path) -> None:
    """An older, green check would stay if publish stopped before it could replace it."""
    old = tmp_path / "emissiongate" / "evaluation"
    old.mkdir(parents=True)
    (old / "evaluation.json").write_text("{}", encoding="utf-8")
    _run("publish", tmp_path, GITHUB_TOKEN="x", EVALUATION=(tmp_path / "none").as_posix())
    (run,) = [c for c in _calls(tmp_path) if " gate-publish " in c]
    assert "/emissiongate/evaluation:/evaluation:ro " in run and list(old.iterdir()) == []


def test_an_unknown_report_is_refused(tmp_path: Path) -> None:
    proc = _run("publish", tmp_path, GITHUB_TOKEN="x", REPORT="none")
    assert proc.returncode == 1 and "report must be" in proc.stderr


def test_artefact_steps_are_skipped_on_a_server() -> None:
    steps = [s for s in ACTION["runs"]["steps"] if "artifact@" in s.get("uses", "")]
    assert len(steps) == 2
    assert all("!endsWith(github.api_url, '/api/v3')" in s["if"] for s in steps)


def test_the_action_passes_inputs_only_through_the_environment() -> None:
    """An expression inside a `run:` script is code injection waiting for a hostile value."""
    for step in ACTION["runs"]["steps"]:
        assert "${{" not in step.get("run", "")
        if "uses" in step:
            assert re.fullmatch(r"actions/[\w-]+@[0-9a-f]{40}", step["uses"])


def test_outputs_are_only_what_matches(tmp_path: Path) -> None:
    result = GateResult(
        pr_number=7,
        base_sha=SHA,
        head_sha=SHA,
        status="ack_required",
        net_kg_co2e_yr=683.517,
        net_kg_co2e_yr_low=1,
        net_kg_co2e_yr_high=2,
        changes=[],
        projections=[],
        suggestions=[],
        ledger_run_id="x\nstatus=pass",
    )
    path = tmp_path / "gate_result.json"
    path.write_text(result.model_dump_json(), encoding="utf-8")
    out = CliRunner().invoke(app, ["gate-outputs", "--result", str(path)])
    assert out.stdout.split() == ["status=ack_required", "net_kg_co2e_yr=683.5", "coverage=0/0"]
    pattern = re.search(r"grep -xE '([^']+)'", _function("report")).group(1)  # type: ignore[union-attr]
    for line in out.stdout.split():
        assert re.fullmatch(pattern, line)
    assert re.fullmatch(pattern, "reason=plan_failed") and re.fullmatch(pattern, "reason=")
    for bad in (
        "reason=`x`",
        "reason=a b",
        "status=pass\nx=y",
        "evidence-path=/",
        "status=PASS",
        "net_kg_co2e_yr=nan",
    ):
        assert not re.fullmatch(pattern, bad)


def test_the_probe_repeats_only_the_check_that_github_is_reachable() -> None:
    """Retrying "is anything else reachable?" until it fails would hide a leak."""
    probe = _function("probe")
    loop = probe[probe.index("for attempt in range") : probe.index("wrong.append")]
    assert "(api, 443)" in loop and loop.count("create_connection") == 1
    rest = probe[probe.index("GitHub API is not reachable") :]
    assert "attempt" not in rest and "retry" not in rest and "sleep" not in rest


def test_publish_allows_only_an_address_the_runner_reaches(tmp_path: Path) -> None:
    """GitHub's name can lead to an address that refuses connections. Building the network around it
    would block publish for the whole job, so it is looked up again."""
    _run("publish", tmp_path, GITHUB_TOKEN="x", RESTRICT_EGRESS="true")
    calls = _calls(tmp_path)
    allowed = [c for c in calls if "ACCEPT" in c and " -I " in c]
    assert len(allowed) == 1 and "-d 192.0.2.2 -p tcp --dport 443" in allowed[0]
    assert "192.0.2.1" not in " ".join(calls)
    (probe,) = [c for c in calls if "--entrypoint python" in c and "PORT=" in c]
    assert "--add-host api.github.com:192.0.2.2" in probe
    added = sorted(
        c.split(" -I ")[1] for c in calls if " -I " in c and c.startswith("sudo iptables")
    )
    removed = sorted(c.split(" -D ")[1] for c in calls if " -D " in c)
    assert added == removed and len(added) == 3  # every rule is taken away again


# ---- the sweep (ADR-0070) -----------------------------------------------------------------------


def _sweep_inputs(tmp: Path) -> dict[str, str]:
    """A plan, loads and prices on the runner, outside the checkout."""
    given = tmp / "given"
    (given / "data" / "metrics").mkdir(parents=True)
    (given / "data" / "prices.json").write_text("{}", encoding="utf-8")
    (given / "plan.json").write_text("{}", encoding="utf-8")
    return {
        "PLAN_JSON": (given / "plan.json").as_posix(),
        "TELEMETRY": (given / "data").as_posix(),
        "CLOUDWATCH": given.as_posix(),
    }


def test_the_sweep_gets_no_token_and_no_network(tmp_path: Path) -> None:
    done = _run("sweep", tmp_path, **_sweep_inputs(tmp_path), DIRECTORY="envs/prod")
    assert done.returncode == 0, done.stderr
    calls = [c for c in _calls(tmp_path) if c.startswith("docker run")]
    assert [" metrics import " in c for c in calls] == [True, False]
    for call in calls:
        assert "--network none" in call and "--read-only" in call and "--cap-drop ALL" in call
        assert "TOKEN" not in call and "AWS_" not in call
    assert ":/estate:ro" in calls[1] and "EG_ESTATE_DIR=/estate/envs/prod" in calls[1]
    assert " run --mode offline --plan-json /plans/plan-json.json --approve" in calls[1]
    assert (tmp_path / "emissiongate" / "out" / "data" / "prices.json").is_file()
    assert "status=done\ndrafts=0" in done.stdout


@pytest.mark.parametrize("command", ["sweep", "queries"])
@pytest.mark.parametrize("name", ["GITHUB_TOKEN", "EG_MEMBERS_TOKEN"])
def test_a_command_that_reads_the_plan_refuses_a_token(
    tmp_path: Path, command: str, name: str
) -> None:
    done = _run(command, tmp_path, **_sweep_inputs(tmp_path), **{name: "synthetic"})
    assert done.returncode != 0 and _calls(tmp_path) == []


@pytest.mark.parametrize("where", ["../other", "/etc", "a/../../b", "C:/x"])
def test_the_sweep_stays_in_the_checkout(tmp_path: Path, where: str) -> None:
    done = _run("sweep", tmp_path, **_sweep_inputs(tmp_path), DIRECTORY=where)
    assert done.returncode != 0 and "directory must be below path" in done.stderr


def test_the_drafts_are_counted_outside_the_container(tmp_path: Path) -> None:
    """The deliver job starts by this number, so nothing that a container prints can be it."""
    write = (
        f'd="{tmp_path.as_posix()}/emissiongate/out/runs/r1/prs"; '
        'case "$*" in *" run --mode "*) mkdir -p "$d"; touch "$d/a.md" "$d/b.escalated.md"; '
        "echo drafts=9;; esac"
    )
    out = tmp_path / "outputs"
    env = _sweep_inputs(tmp_path) | {"GITHUB_OUTPUT": out.as_posix(), "CONTAINER": write}
    assert _run("sweep", tmp_path, **env).returncode == 0
    assert out.read_text(encoding="utf-8").splitlines() == ["status=done", "drafts=1"]


def _swept(tmp: Path, *runs: str) -> dict[str, str]:
    for run in runs:
        (tmp / "swept" / run).mkdir(parents=True)
        (tmp / "swept" / run / "evidence.json").write_text("{}", encoding="utf-8")
    (tmp / "swept").mkdir(exist_ok=True)
    return {
        "SWEEP_RUN": (tmp / "swept").as_posix(),
        "ENVIRONMENT": "emissiongate-sweep",
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_TOKEN": "synthetic-token",
    }


def test_deliver_reaches_only_github_and_names_who_must_approve(tmp_path: Path) -> None:
    env = _swept(tmp_path, "r1") | {"RESTRICT_EGRESS": "true"}
    done = _run("deliver", tmp_path, **env)
    assert (
        "the firewall rules did not take effect" in done.stderr
    )  # with a `sudo` that does nothing
    body = _function("deliver")
    order = ["restricted_network", "listener", "probe", "refusals", "GITHUB_TOKEN -e"]
    assert [body.index(x) for x in order] == sorted(body.index(x) for x in order)


def test_deliver_never_puts_the_token_on_a_command_line(tmp_path: Path) -> None:
    done = _run("deliver", tmp_path, **_swept(tmp_path, "r1"))
    assert done.returncode == 0, done.stderr
    assert not [c for c in _calls(tmp_path) if "synthetic-token" in c]
    (call,) = [c for c in _calls(tmp_path) if " deliver /in/r1 " in c]
    assert "--checkout /estate --environment emissiongate-sweep" in call
    assert "-e GITHUB_ACTIONS=true -e GITHUB_RUN_ID -e GITHUB_RUN_ATTEMPT" in call
    assert "--approve" not in call
    assert ":/estate:ro" in call and ":/in:ro" in call


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"ENVIRONMENT": ""}, "whose reviewers approved"),
        ({"GITHUB_TOKEN": ""}, "needs github-token"),
        ({"GITHUB_RUN_ID": "x"}, "GitHub Actions"),
        ({"GITHUB_RUN_ATTEMPT": "2"}, "start a new one"),
        ({"GITHUB_RUN_ATTEMPT": ""}, "start a new one"),
        ({"SWEEP_RUN": "/no/such"}, "sweep-run is missing"),
    ],
)
def test_deliver_refuses_what_it_cannot_check(tmp_path: Path, changes: dict, why: str) -> None:
    done = _run("deliver", tmp_path, **(_swept(tmp_path, "r1") | changes))
    assert done.returncode != 0 and why in done.stderr
    assert not [c for c in _calls(tmp_path) if " deliver " in c]


@pytest.mark.parametrize("runs", [(), ("a", "b"), ("a b",)])
def test_deliver_wants_one_run_with_a_plain_name(tmp_path: Path, runs: tuple[str, ...]) -> None:
    assert _run("deliver", tmp_path, **_swept(tmp_path, *runs)).returncode != 0


def test_the_queries_are_made_without_a_network(tmp_path: Path) -> None:
    inputs = _sweep_inputs(tmp_path) | {"PROJECT": "envs/prod"}
    assert _run("queries", tmp_path, **inputs).returncode == 0
    (call,) = [c for c in _calls(tmp_path) if " metrics queries " in c]
    assert "--network none" in call and "--project envs/prod" in call
    assert (tmp_path / "emissiongate" / "queries" / "answers").is_dir()
