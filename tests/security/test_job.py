"""The gate as one job of a pipeline that has planned already (ADR-0072). Real git, no network."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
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
        self.plan = self.repo / "plan.json"
        self.keep = tmp_path / "kept"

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
        tip = {"commit": {"id": git(self.repo, "rev-parse", "main")}}
        respx.get(f"{SITE}/projects/acme%2Flive/repository/branches/main").respond(json=tip)
        respx.get(f"{SITE}/user").respond(json={"id": BOT})
        return respx.post(f"{MR}/notes").respond(json={"id": 6})

    def run(self, *more: str) -> tuple[int, str]:
        args = ["--plan", str(self.plan), "--pr", "7", "--repo", "acme/live", "--gitlab", SITE]
        args += ["--target", "main"]
        where = ["--checkout", str(self.repo), "--keep", str(self.keep)]
        done = CliRunner().invoke(app, ["gate-job", *args, *where, *more])
        return done.exit_code, done.output


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pipeline:
    for name in ("EG_RUNS_DIR", "EG_DATA_DIR", "EG_TOFU_PLUGIN_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EG_DATA_ORIGIN", "customer")
    monkeypatch.setenv("GITLAB_TOKEN", "test-token-not-real")
    monkeypatch.setenv("COLUMNS", "200")
    found = Pipeline(tmp_path)
    found.write()
    monkeypatch.chdir(found.repo)  # as a job of a pipeline begins
    return found


def body(route: respx.Route) -> str:
    return json.loads(route.calls[0].request.content)["body"]


@respx.mock
def test_an_increase_fails_the_job_and_the_comment_says_how_to_accept_it(job: Pipeline) -> None:
    route = job.gitlab()
    code, out = job.run()
    said = body(route)
    assert code == 1 and "gate status: ack_required" in out
    assert said.startswith(MARKER) and f"`{job.head} Needed for the launch in May`" in said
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
    named = f"{job.head} Needed for the launch in May"
    respx.get(f"{MR}/notes").respond(
        json=[
            {
                "id": 5,
                "body": named,
                "system": False,
                "author": {"id": ALICE},
                "created_at": "1",
                "updated_at": "1",
            }
        ]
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
    start = job.head
    job.head = commit(job.repo, ".emissiongate/config.yml", loose)
    job.gitlab()
    assert job.run()[0] == 1  # not the merge request's own
    git(job.repo, "checkout", "-q", "main")
    commit(job.repo, ".emissiongate/config.yml", loose)
    git(job.repo, "checkout", "-q", "-B", "change", start)
    job.head = start
    git(job.repo, "merge", "-q", "--no-edit", "main")
    job.gitlab()
    shutil.rmtree(job.keep)
    assert job.run()[0] == 0


def _refused(job: Pipeline, why: str) -> None:
    shutil.rmtree(job.keep, ignore_errors=True)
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
    job.gitlab()
    _refused(job, "lacks commits of 'main'")
    # What the checkout calls the target is not asked: code that planned here could have set it.
    git(job.repo, "update-ref", "refs/remotes/origin/main", job.head)
    _refused(job, "lacks commits of 'main'")


@respx.mock
def test_a_branch_of_ones_own_does_not_bring_its_own_thresholds(job: Pipeline) -> None:
    job.gitlab(target_branch="lax")
    _refused(job, "goes to 'lax', which is not a branch this job is for")


@respx.mock
def test_the_plan_is_of_exactly_this_merge(job: Pipeline) -> None:
    """Somebody pushes more, and takes it back while its job runs, so that an acceptance of the
    first commit would count for the second."""
    job.gitlab()
    commit(job.repo, "main.tf", "# much more\n")
    _refused(job, "it has other changes too")


@respx.mock
def test_a_merge_does_not_run_what_the_checkouts_settings_name(job: Pipeline) -> None:
    for branch, name in (("main", "a"), ("change", "b")):
        git(job.repo, "checkout", "-q", branch)
        commit(job.repo, "both.tf", "".join(f"# {i}{name if i == 5 else ''}\n" for i in range(9)))
    ran = job.repo.parent / "ran"
    git(job.repo, "config", "merge.x.driver", f"touch '{ran.as_posix()}'")
    (job.repo / ".git" / "info").mkdir(exist_ok=True)
    (job.repo / ".git" / "info" / "attributes").write_text("* merge=x\n", encoding="utf-8")
    job.head = git(job.repo, "rev-parse", "HEAD")
    git(job.repo, "merge", "-q", "--no-edit", "-s", "ours", "main")
    ran.unlink(missing_ok=True)
    job.gitlab()
    _refused(job, "it cannot be told what merging gives")
    assert not ran.exists()


@respx.mock
def test_a_refusal_is_in_the_ledger(job: Pipeline) -> None:
    job.gitlab(state="merged")
    _refused(job, "is not open")
    (run,) = job.keep.iterdir()
    about = json.loads((run / "evidence.json").read_text(encoding="utf-8"))
    assert "refused" in json.dumps(about) and "head_moved" in json.dumps(about)
    with closing(sqlite3.connect(run / "ledger.sqlite")) as db:
        assert "gitlab.pull" in "\n".join(db.iterdump())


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
def test_a_plan_that_is_a_link_or_has_one_is_not_read(job: Pipeline, tmp_path: Path) -> None:
    job.gitlab()
    real, job.plan = job.plan, tmp_path / "link.json"
    try:
        job.plan.symlink_to(real)
    except OSError:
        pytest.skip("this account may not make links")
    _refused(job, "symbolic link")
    plans = tmp_path / "plans"
    plans.mkdir()
    (plans / "web.json").symlink_to(real)
    job.plan = plans
    _refused(job, "something else than files")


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


ORG = "https://dev.azure.com/acme"
GIT_API = f"{ORG}/live/_apis/git/repositories/estate"
LEA = "a0000000-0000-4000-8000-000000000000"


def _azure(job: Pipeline, *comments: str) -> respx.Route:
    who, at = {"id": LEA}, "2026-12-29T10:00:00Z"
    respx.get(f"{GIT_API}/pullRequests/7").respond(
        json={
            "pullRequestId": 7,
            "status": "active",
            "targetRefName": "refs/heads/main",
            "lastMergeSourceCommit": {"commitId": job.head},
            "createdBy": {"id": "b" + LEA[1:]},
        }
    )
    tip = {"name": "refs/heads/main", "objectId": git(job.repo, "rev-parse", "main")}
    respx.get(f"{GIT_API}/refs").respond(json={"value": [tip]})
    times = {"publishedDate": at, "lastContentUpdatedDate": at}
    threads = [
        {
            "id": n,
            "comments": [{"id": 1, "author": who, "content": c, "commentType": "text"} | times],
        }
        for n, c in enumerate(comments)
    ]
    respx.get(f"{GIT_API}/pullRequests/7/threads").respond(json={"value": threads})
    ours = {"id": 99, "comments": [{"id": 1, "author": {"id": "c" + LEA[1:]}}]}
    return respx.post(f"{GIT_API}/pullRequests/7/threads").respond(json=ours)


@respx.mock
def test_on_azure_only_somebody_the_policy_names_can_accept(
    job: Pipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", "test-token-not-real")

    def run() -> tuple[int, str, Path]:
        shutil.rmtree(job.keep, ignore_errors=True)
        args = ["--plan", str(job.plan), "--pr", "7", "--repo", "live/estate", "--azure", ORG]
        args += ["--target", "main", "--checkout", str(job.repo), "--keep", str(job.keep)]
        done = CliRunner().invoke(app, ["gate-job", *args])
        (kept,) = job.keep.iterdir()
        again = CliRunner().invoke(app, ["gate", "--replay", str(kept)])
        assert again.exit_code == 0, again.output
        return done.exit_code, (kept / "comment.md").read_text(encoding="utf-8"), kept

    yes = f"{LABEL} {job.head} Needed for the launch in May"
    _azure(job, yes)
    code, said, kept = run()
    assert code == 1 and "the policy names no `users`" in said.replace("\\", "")
    assert f"the policy does not name the user `{LEA}`" in said.replace("\\", "")
    assert f"`{yes}`" in said and "adds the label" not in said
    copy = job.repo.parent / "copy"
    monkeypatch.setenv("EG_PSEUDONYM_KEY", "k" * 32)
    done = CliRunner().invoke(app, ["evidence", "pseudonymise", str(kept), "--out", str(copy)])
    assert done.exit_code == 0, done.output  # the ID of whoever tried is a name, too
    assert not [f for f in copy.rglob("*") if f.is_file() and LEA.encode() in f.read_bytes()]

    start = job.head
    git(job.repo, "checkout", "-q", "main")
    policy = f"version: 1\ngate: {{approval: {{approvers: {{users: [{LEA}], teams: [leads]}}}}}}\n"
    commit(job.repo, ".emissiongate/config.yml", policy)
    git(job.repo, "checkout", "-q", "-B", "change", start)
    git(job.repo, "merge", "-q", "--no-edit", "main")
    _azure(job, yes)
    code, said, _ = run()
    assert code == 0 and f"**Accepted** by `{LEA}`" in said, said

    # A team that may accept elsewhere is not asked about here.
    ledger = b"".join(f.read_bytes() for f in job.keep.rglob("ledger.sqlite"))
    assert b"azure.acceptance" in ledger and b"azure.member" not in ledger
