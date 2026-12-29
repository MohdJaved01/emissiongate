"""The gate as one job of a pipeline that has planned already (ADR-0072). Real git, no network."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import plandocs as d
import pytest
import respx
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.tools.scm import MARKER

SITE = "https://gitlab.com/api/v4"
MR = f"{SITE}/projects/acme%2Flive/merge_requests/7"
WEB = "aws_autoscaling_group.web"
LABEL = "eg/carbon-accepted"
ALICE, BOT = 11, 99
WHO = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", *WHO, *args], cwd=repo, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def commit(repo: Path, name: str, text: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


class Pipeline:
    """A checkout as the job has it: the merge of a merge request into its target."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "checkout"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.base = commit(self.repo, "main.tf", "# before\n")
        git(self.repo, "checkout", "-q", "-b", "change")
        self.head = commit(self.repo, "main.tf", "# after\n")
        self.target()
        self.plan = self.repo / "plan.json"
        self.keep = tmp_path / "kept"

    def target(self) -> None:
        git(self.repo, "update-ref", "refs/remotes/origin/main", "main")

    def write(self, before: int = 6, after: int = 60) -> None:
        changes = [
            d.change(WEB, "update", d.asg(before), d.asg(after)),
            d.change("aws_launch_template.t", "no-op", d.template(), d.template()),
        ]
        self.plan.write_bytes(d.raw(d.plan(changes, configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG])))

    def gitlab(self, **changed: object) -> respx.Route:
        item = {
            "iid": 7,
            "state": "opened",
            "sha": self.head,
            "target_branch": "main",
            "author": {"id": 12, "username": "bob"},
            "labels": [],
            "web_url": "https://gitlab.com/acme/live/-/merge_requests/7",
        }
        respx.get(MR).respond(json=item | changed)
        respx.get(f"{MR}/notes").respond(json=[])
        respx.get(f"{SITE}/user").respond(json={"id": BOT})
        return respx.post(f"{MR}/notes").respond(json={"id": 6})

    def run(self, *more: str) -> tuple[int, str]:
        args = ["--plan", str(self.plan), "--pr", "7", "--repo", "acme/live", "--gitlab", SITE]
        where = ["--checkout", str(self.repo), "--keep", str(self.keep)]
        done = CliRunner().invoke(app, ["gate-job", *args, *where, *more])
        return done.exit_code, done.output


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pipeline:
    for name in ("EG_RUNS_DIR", "EG_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EG_DATA_DIR", str(tmp_path / "telemetry"))
    monkeypatch.setenv("EG_DATA_ORIGIN", "customer")
    monkeypatch.setenv("GITLAB_TOKEN", "test-token-not-real")
    monkeypatch.setenv("COLUMNS", "200")
    found = Pipeline(tmp_path)
    found.write()
    return found


def body(route: respx.Route) -> str:
    return json.loads(route.calls[0].request.content)["body"]


@respx.mock
def test_an_increase_fails_the_job_and_the_comment_says_how_to_accept_it(job: Pipeline) -> None:
    route = job.gitlab()
    code, out = job.run()
    said = body(route)
    assert code == 1 and "gate status: ack_required" in out
    assert said.startswith(MARKER) and f"`{job.head[:8]} Needed for the launch in May`" in said
    assert "review" not in said.split("**What to do.**")[1].split("\n")[0]
    (run,) = job.keep.iterdir()
    result = json.loads((run / "gate_result.json").read_text(encoding="utf-8"))
    assert (result["base_sha"], result["head_sha"]) == (job.base, job.head)
    assert not list(job.keep.rglob("plan.json"))  # it holds secrets
    for command in (["evidence", "verify"], ["gate", "--replay"]):
        done = CliRunner().invoke(app, [*command, str(run)])
        assert done.exit_code == 0, done.output  # the comment is made again in GitLab's words


@respx.mock
def test_once_a_person_has_accepted_the_job_passes(job: Pipeline) -> None:
    route = job.gitlab(labels=[LABEL])
    respx.get(f"{MR}/resource_label_events").respond(
        json=[
            {
                "id": 1,
                "action": "add",
                "label": {"name": LABEL},
                "user": {"id": ALICE, "username": "alice.b"},
            }
        ]
    )
    named = f"{job.head[:8]} Needed for the launch in May"
    respx.get(f"{MR}/notes").respond(
        json=[{"id": 5, "body": named, "system": False, "author": {"id": ALICE}}]
    )
    respx.get(f"{SITE}/users/{ALICE}").respond(json={"bot": False})
    respx.get(f"{SITE}/projects/acme%2Flive/members/all/{ALICE}").respond(
        json={"state": "active", "access_level": 30}
    )
    code, out = job.run()
    assert code == 0 and "gate status: accepted" in out, out
    assert "**Accepted** by @alice.b" in body(route) and "Needed for the launch" in body(route)


@respx.mock
def test_a_small_change_passes(job: Pipeline) -> None:
    job.write(before=6, after=5)
    route = job.gitlab()
    assert job.run()[0] == 0 and "✅ pass" in body(route)


@respx.mock
def test_the_thresholds_are_those_of_the_target_branch(job: Pipeline) -> None:
    loose = "version: 1\ngate:\n  warn_kg_co2e_yr: 90000\n  ack_kg_co2e_yr: 90000\n"
    job.head = commit(job.repo, ".emissiongate/config.yml", loose)
    job.gitlab()
    assert job.run()[0] == 1  # not the merge request's own
    git(job.repo, "checkout", "-q", "main")
    commit(job.repo, ".emissiongate/config.yml", loose)
    git(job.repo, "checkout", "-q", "change")
    git(job.repo, "merge", "-q", "--no-edit", "-X", "ours", "main")
    job.target()
    shutil.rmtree(job.keep)
    assert job.run()[0] == 0


def _refused(job: Pipeline, why: str) -> None:
    code, out = job.run()
    assert code == 2 and why in " ".join(out.split()), out


@respx.mock
def test_a_job_for_an_older_push_stops(job: Pipeline) -> None:
    route = job.gitlab(sha="c" * 40)
    _refused(job, "a newer push has a run of its own")
    assert not route.called


@respx.mock
def test_a_plan_without_the_targets_commits_is_not_read(job: Pipeline) -> None:
    git(job.repo, "checkout", "-q", "main")
    commit(job.repo, "other.tf", "# merged since\n")
    git(job.repo, "checkout", "-q", "change")
    job.target()
    job.gitlab()
    _refused(job, "lacks commits of the target branch")
    git(job.repo, "update-ref", "-d", "refs/remotes/origin/main")
    _refused(job, "fetch the target branch")


@respx.mock
def test_a_plan_that_the_merge_request_brought_is_not_read(job: Pipeline) -> None:
    job.head = commit(job.repo, "plan.json", job.plan.read_text(encoding="utf-8"))
    job.gitlab()
    _refused(job, "the pull request could have written it")
    plans = job.repo / "plans"
    job.head = commit(job.repo, "plans/web.json", "{}")
    job.gitlab()
    job.plan = plans
    _refused(job, "the pull request could have written it")


@respx.mock
def test_without_a_plan_or_an_open_merge_request_there_is_no_result(job: Pipeline) -> None:
    job.gitlab()
    job.plan.unlink()
    _refused(job, "there is no plan")
    job.gitlab(state="merged")
    _refused(job, "is not open")


@respx.mock
def test_a_comment_that_could_not_be_written_is_not_a_pass(job: Pipeline) -> None:
    job.write(before=6, after=5)
    job.gitlab().respond(403)
    assert job.run()[0] == 2
