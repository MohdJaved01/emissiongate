"""The delivery's GitHub adapter, against recorded shapes of GitHub's API. No network."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from emissiongate.tools.scm import ScmError
from emissiongate.tools.scm.fixes import GitHubFixes
from emissiongate.tools.scm.github import API

REPO = "example/infra"
AT = f"{API}/repos/{REPO}"
BRANCH = "emissiongate/rightsize-web-0123456789"
SHA = "a" * 40


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> GitHubFixes:
    monkeypatch.setattr("emissiongate.tools.scm.github.time.sleep", lambda s: None)
    return GitHubFixes("synthetic-token", REPO)


def _pull(number: int, **changes: object) -> dict:
    return {
        "number": number,
        "state": "open",
        "merged_at": None,
        "closed_at": None,
        "created_at": "2026-10-05T10:00:00Z",
        "updated_at": "2026-10-05T12:00:00Z",
        "labels": [{"name": "b"}, {"name": "a"}],
        "head": {"ref": BRANCH, "sha": SHA, "repo": {"full_name": "Example/Infra"}},
        "html_url": f"https://example.invalid/{number}",
        "body": None,
    } | changes


@respx.mock
def test_a_branch_that_is_not_there_is_none(host: GitHubFixes) -> None:
    respx.get(f"{AT}/git/ref/heads/main").respond(json={"object": {"sha": SHA}})
    respx.get(f"{AT}/git/ref/heads/{BRANCH}").respond(404)
    assert (host.head("main"), host.head(BRANCH)) == (SHA, None)
    respx.get(f"{AT}/git/ref/heads/other").respond(403)
    with pytest.raises(ScmError):  # not "no such branch"
        host.head("other")


@respx.mock
def test_ours_are_the_open_ones_and_those_of_the_time_asked_for(host: GitHubFixes) -> None:
    other = {"ref": "feature", "sha": SHA, "repo": {"full_name": REPO}}
    old = _pull(1, created_at="2026-01-01T00:00:00Z")
    new = _pull(3, state="closed", closed_at="2026-10-05T11:00:00Z")
    closed = {"state": "closed", "created_at": "2026-01-01T00:00:00Z"}
    merged = _pull(5, **closed, closed_at="2026-10-04T11:00:00Z")  # opened long before
    talked = _pull(6, **closed, closed_at="2026-02-01T00:00:00Z")  # somebody wrote a comment
    before = _pull(7, **closed, updated_at="2026-02-01T00:00:00Z")

    def answer(request: httpx.Request) -> httpx.Response:
        opened = request.url.params["state"] == "open"
        return httpx.Response(
            200, json=[old] if opened else [_pull(4, head=other), new, merged, talked, before]
        )

    respx.get(f"{AT}/pulls").mock(side_effect=answer)
    assert [p.number for p in host.ours(datetime(2026, 9, 29, tzinfo=UTC))] == [1, 3, 5]


@respx.mock
def test_a_comparison_that_may_be_cut_short_is_an_error(host: GitHubFixes) -> None:
    where = respx.get(url__startswith=f"{AT}/compare/")
    one = {"filename": "envs/web.tf", "status": "modified", "sha": "b" * 40}
    moved = {"filename": "n", "status": "renamed", "sha": "c" * 40, "previous_filename": "o"}
    where.respond(json={"files": [one, moved, one | {"filename": "x", "status": "removed"}]})
    found = host.difference(SHA, BRANCH)
    assert found == {"envs/web.tf": "b" * 40, "n": "c" * 40, "o": None, "x": None}
    where.respond(json={"files": [one] * 300})
    with pytest.raises(ScmError, match="300"):
        host.difference(SHA, BRANCH)


@respx.mock
def test_only_a_person_approves(host: GitHubFixes) -> None:
    def by(login: str, state: str = "approved", kind: str = "User") -> dict:
        user = {"login": login, "type": kind}
        return {"state": state, "user": user, "environments": [{"name": "sweep"}]}

    answers = [by("ann"), by("bob", "rejected"), by("a-bot[bot]", kind="Bot")]
    respx.get(f"{AT}/actions/runs/12/approvals").respond(json=answers)
    assert [(a.login, a.environments) for a in host.approvals("12")] == [("ann", ("sweep",))]


@respx.mock
def test_a_file_is_written_only_over_the_one_that_was_read(host: GitHubFixes) -> None:
    put = respx.put(f"{AT}/contents/envs/web.tf")
    put.respond(json={"commit": {"sha": "d" * 40}})
    assert host.commit(BRANCH, "envs/web.tf", b"new\n", "b" * 40, "why") == "d" * 40
    doc = json.loads(put.calls[0].request.content)
    assert (doc["sha"], doc["branch"]) == ("b" * 40, BRANCH)
    assert base64.b64decode(doc["content"]) == b"new\n"
    put.respond(409)
    with pytest.raises(ScmError):
        host.commit(BRANCH, "envs/web.tf", b"new\n", "b" * 40, "why")


@respx.mock
def test_a_write_without_an_answer_is_not_sent_again(host: GitHubFixes) -> None:
    put = respx.put(f"{AT}/contents/envs/web.tf").mock(side_effect=httpx.ReadTimeout)
    with pytest.raises(ScmError):
        host.commit(BRANCH, "envs/web.tf", b"new\n", "", "why")
    assert put.call_count == 1
    # The branch and the pull request were made, and only the answers got lost.
    respx.post(f"{AT}/git/refs").mock(side_effect=httpx.ReadTimeout)
    respx.get(f"{AT}/git/ref/heads/{BRANCH}").respond(json={"object": {"sha": SHA}})
    host.create_branch(BRANCH, SHA)
    made = respx.post(f"{AT}/pulls").mock(side_effect=httpx.ReadTimeout)
    respx.get(f"{AT}/pulls").respond(json=[_pull(9)])
    assert host.open(BRANCH, "main", "t", "b") == (9, "https://example.invalid/9")
    assert made.call_count == 1


@pytest.mark.parametrize("name", ["main", "emissiongate/../main", "emissiongate/", "feature/x"])
def test_it_writes_to_no_branch_but_its_own(host: GitHubFixes, name: str) -> None:
    """No request is made at all: with respx off, one would be an error of the network."""
    with pytest.raises(ScmError, match="not a branch of ours"):
        host.create_branch(name, SHA)
    with pytest.raises(ScmError, match="not a branch of ours"):
        host.commit(name, "x.tf", b"", "", "m")
    with pytest.raises(ScmError, match="not a branch of ours"):
        host.open(name, "main", "t", "b")
