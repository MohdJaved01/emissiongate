"""The examples for GitLab, Jenkins (ADR-0072), Azure DevOps and Bitbucket (ADR-0073): what they
give the job, and what they refuse.

None has run on a server of its platform: these tests read the files and run the script with a
`docker` that only writes down how it was called."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.main import get_command

from emissiongate.cli import app

ROOT = Path(__file__).resolve().parents[2]
GITLAB = ROOT / "examples" / "gitlab" / "templates" / "gate.yml"
AZURE = ROOT / "examples" / "azure-devops" / "gate.yml"
BITBUCKET = ROOT / "examples" / "bitbucket" / "bitbucket-pipelines.yml"
JENKINS = ROOT / "examples" / "jenkins"
SCRIPT = JENKINS / "resources" / "emissiongate" / "gate.sh"
IMAGE = "ghcr.io/mohdjaved01/emissiongate@sha256:" + "a" * 64
OPTIONS = {
    o
    for p in get_command(app).commands["gate-job"].params
    for o in p.opts  # type: ignore[attr-defined]
}


def _azure() -> tuple[dict, dict]:
    doc = yaml.safe_load(AZURE.read_text(encoding="utf-8"))
    (job,) = doc["jobs"]
    (step,) = [s for s in job["steps"] if "bash" in s]
    return job, step


def _bitbucket() -> list[dict]:
    doc = yaml.safe_load(BITBUCKET.read_text(encoding="utf-8"))
    return [s["step"] for s in doc["pipelines"]["pull-requests"]["**"]]


def _template(**inputs: str) -> dict:
    head, body = yaml.safe_load_all(GITLAB.read_text(encoding="utf-8"))
    declared = head["spec"]["inputs"]
    text = GITLAB.read_text(encoding="utf-8").split("\n---\n")[1]
    values = {k: v.get("default") for k, v in declared.items()} | inputs
    for name, value in values.items():
        assert value is not None, f"{name} has no default"
        if pattern := declared[name].get("regex"):
            assert re.search(pattern, value), name
        text = text.replace(f"$[[ inputs.{name} ]]", value)
    assert "$[[" not in text and body
    return yaml.safe_load(text)["emissiongate"]


def test_the_gitlab_job_reads_a_plan_and_decides_by_itself() -> None:
    job = _template(image=IMAGE)
    script = "\n".join(job["script"])
    given = set(re.findall(r"--[a-z]+(?= )", script.split("gate-job")[1]))
    assert given <= OPTIONS and "--target" in given
    assert job["artifacts"]["paths"] == ["emissiongate-evidence-$CI_JOB_ID/"]
    assert not re.search(r"\btofu\b|\bterraform\b|git (fetch|merge)", script)
    assert job["allow_failure"] is False and job["needs"] == [{"job": "plan", "artifacts": True}]
    assert job["variables"]["GIT_DEPTH"] == "0"


def test_the_gitlab_token_is_for_this_job_alone_and_goes_to_a_written_address() -> None:
    job = _template(image=IMAGE)
    assert job["environment"] == {"name": "emissiongate", "action": "verify"}
    assert job["inherit"] == {"default": False, "variables": False}
    script = "\n".join(job["script"])
    assert '--gitlab "https://gitlab.com/api/v4"' in script and "CI_API" not in script
    assert "TOKEN" not in script


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("image", "ghcr.io/mohdjaved01/emissiongate:0.9.0"),
        ("api-url", "http://gitlab.example.com/api/v4"),
        ("plan", 'x" ; echo'),
    ],
)
def test_the_gitlab_template_refuses(name: str, value: str) -> None:
    with pytest.raises(AssertionError, match=name):
        _template(**({"image": IMAGE} | {name: value}))


class Agent:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.workspace = tmp_path / "ws"
        self.workspace.mkdir()
        self.outside = tmp_path / "ws@tmp"
        self.outside.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        docker = self.bin / "docker"
        docker.write_text(
            '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > calls\n'
            'echo "${GITLAB_TOKEN:-none} ${GITHUB_TOKEN:-none}" > tokens\n'
            'exit "${DOCKER_EXIT:-0}"\n',
            encoding="utf-8",
            newline="\n",
        )
        docker.chmod(0o755)

    def run(self, plan: str, script: str = "", **env: str) -> tuple[int, list[str], str]:
        given = {
            "EG_IMAGE": IMAGE,
            "EG_REPO": "acme/live",
            "EG_PR": "7",
            "EG_TARGET": "main",
            "EG_PLAN": plan,
            "EG_GITHUB": "https://api.github.com",
            "EG_GITLAB": "",
            "EG_KEEP": "ws/emissiongate-evidence",
            "EG_TOKEN": "test-token-not-real",
            "EG_USER": "123456",
            "WORKSPACE": "ws",
            "MSYS_NO_PATHCONV": "1",
        }
        text = script or SCRIPT.read_text(encoding="utf-8")
        script = f'export PATH="$PWD/bin:$PATH"\n{text}'
        done = subprocess.run(
            ["bash"],
            input=script.encode(),
            cwd=self.tmp,
            env=os.environ | given | env,
            capture_output=True,
        )
        calls = self.tmp / "calls"
        args = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
        return done.returncode, args, done.stderr.decode()


@pytest.fixture
def agent(tmp_path: Path) -> Agent:
    return Agent(tmp_path)


def test_jenkins_runs_the_job_locked_down_and_the_token_is_not_an_argument(agent: Agent) -> None:
    (agent.outside / "plan.json").write_text("{}", encoding="utf-8")
    code, args, err = agent.run("ws@tmp/plan.json", DOCKER_EXIT="1")
    assert code == 1, err  # the job's own answer
    line = " ".join(args)
    for flag in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges"):
        assert flag in line
    assert "/ws:/estate:ro" in line and "/ws@tmp/plan.json:/plan:ro" in line
    assert "test-token-not-real" not in line and "-e GITHUB_TOKEN" in line
    assert "EG_GITHUB_APP_ID=123456" in line
    ours = line.split(IMAGE)[1]
    assert set(re.findall(r"--[a-z]+", ours)) <= OPTIONS and "--gitlab" not in ours


def test_jenkins_archives_no_evidence_that_the_pull_request_brought(agent: Agent) -> None:
    forged = agent.workspace / "emissiongate-evidence" / "run"
    forged.mkdir(parents=True)
    code, args, _ = agent.run("ws/none.json")
    assert code == 2 and not args and not forged.exists()


def test_jenkins_leaves_a_plan_in_the_workspace_there_so_that_a_committed_one_is_noticed(
    agent: Agent,
) -> None:
    (agent.workspace / "plan.json").write_text("{}", encoding="utf-8")
    code, args, err = agent.run("ws/plan.json", EG_GITLAB="https://gitlab.com/api/v4")
    assert code == 0, err
    line = " ".join(args)
    assert "--plan /estate/plan.json" in line and ":/plan" not in line
    assert "--gitlab https://gitlab.com/api/v4" in line and "GITHUB_TOKEN" not in line
    assert (agent.tmp / "tokens").read_text(encoding="utf-8").split() == [
        "test-token-not-real",
        os.environ.get("GITHUB_TOKEN", "none"),
    ]


@pytest.mark.parametrize(
    "wrong",
    [{"EG_IMAGE": "emissiongate:latest"}, {"EG_PR": "7 --post"}, {"EG_PLAN": "ws/none.json"}],
)
def test_jenkins_refuses_what_it_cannot_use(agent: Agent, wrong: dict[str, str]) -> None:
    (agent.workspace / "plan.json").write_text("{}", encoding="utf-8")
    code, args, _ = agent.run(**({"plan": "ws/plan.json"} | wrong))
    assert code == 2 and not args


def test_the_jenkins_library_puts_no_value_into_the_script() -> None:
    text = (JENKINS / "vars" / "emissiongate.groovy").read_text(encoding="utf-8")
    assert re.findall(r"\bsh\b[^\n]*", text.split("withEnv")[1]) == [
        "sh label: 'EmissionGate', script: libraryResource('emissiongate/gate.sh')"
    ]
    used = set(re.findall(r"\$\{?(EG_[A-Z]+)", SCRIPT.read_text(encoding="utf-8")))
    given = set(re.findall(r'"(EG_[A-Z]+)=', text)) | {"EG_TOKEN", "EG_USER"}
    assert used - {"EG_GITHUB", "EG_MEMBERS"} == given - {"EG_GITHUB"}


def _azure_run(agent: Agent, **env: str) -> tuple[int, list[str], str]:
    given = {
        "EG_ORGANISATION": "https://dev.azure.com/acme",
        "EG_REPOSITORY": "live/estate",
        "EG_CHECKOUT": "/w/1/s",
        "EG_PLANS": "/w/1/plan",
        "EG_KEEP": "kept",
        "SYSTEM_ACCESSTOKEN": "test-token-not-real",
    }
    return agent.run("", script=_azure()[1]["bash"], **(given | env))


def test_the_azure_job_is_locked_down_and_the_token_is_not_an_argument(agent: Agent) -> None:
    code, args, err = _azure_run(agent, DOCKER_EXIT="1")
    assert code == 1, err
    line = " ".join(args)
    for flag in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges"):
        assert flag in line
    assert "/w/1/s:/estate:ro" in line and "/w/1/plan:/plans:ro" in line
    assert "test-token-not-real" not in line and "-e SYSTEM_ACCESSTOKEN" in line
    ours = set(re.findall(r"--[a-z]+", line.split(IMAGE)[1]))
    assert ours <= OPTIONS and {"--azure", "--target"} <= ours


@pytest.mark.parametrize(
    "wrong", [{"EG_IMAGE": "emissiongate:latest"}, {"EG_PR": "$(System.PullRequest.PullRequestId)"}]
)
def test_the_azure_job_refuses_what_it_cannot_use(agent: Agent, wrong: dict[str, str]) -> None:
    code, args, _ = _azure_run(agent, **wrong)
    assert code == 2 and not args


def test_the_azure_job_gets_the_token_of_the_job_and_leaves_none_behind() -> None:
    job, step = _azure()
    assert step["env"]["SYSTEM_ACCESSTOKEN"] == "$(System.AccessToken)"
    assert "${{" not in step["bash"] and "$(System" not in step["bash"]  # nothing is put into it
    assert job["steps"][0] == {"checkout": "self", "fetchDepth": 0, "persistCredentials": False}
    used = set(re.findall(r"\$\{?(EG_[A-Z]+)", step["bash"]))
    assert used == {k for k in step["env"] if k.startswith("EG_")}


def test_on_bitbucket_the_token_is_for_the_step_that_runs_no_code() -> None:
    plan, carbon = _bitbucket()
    assert "deployment" not in plan and carbon["deployment"] == "emissiongate"
    script = "\n".join(carbon["script"])
    assert not re.search(r"\btofu\b|\bterraform\b|TOKEN", script)
    given = set(re.findall(r"--[a-z]+(?= )", script.split("gate-job")[1]))
    assert given <= OPTIONS and {"--bitbucket", "--target"} <= given


def test_only_a_plan_without_secrets_is_handed_on_where_others_can_read_it() -> None:
    plan = _bitbucket()[0]
    assert plan["artifacts"] == ["plan.json"]
    (made,) = [ln for ln in plan["script"] if ln.endswith("> plan.json")]
    assert " plan-strip " in made and "--network none" in made
    docs = (ROOT / "docs" / "PIPELINES.md").read_text(encoding="utf-8")
    azure = docs.split("## Azure DevOps")[1].split("\n## ")[0]
    assert "plan-strip /plan.json" in azure
