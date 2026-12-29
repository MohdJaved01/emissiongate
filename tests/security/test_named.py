"""Azure DevOps and Bitbucket: who accepted, what we write and remove, and where the token goes
(ADR-0073). No network: respx. The answers are made up from each platform's documentation."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from emissiongate.tools.scm import MARKER, Fits, ScmError, connect_azure
from emissiongate.tools.scm.azure import Azure
from emissiongate.tools.scm.bitbucket import HIDDEN, Bitbucket
from emissiongate.tools.scm.named import Comment, accepted

HEAD, OLD = "a1b2c3d4" * 5, "b" * 40
LABEL = "eg/carbon-accepted"
ALICE, BOB, BOT = (f"{n}0000000-0000-4000-8000-000000000000" for n in "abc")
WHY = "Needed for the launch in May"
YES = f"{LABEL} {HEAD} {WHY}"
ORG = "https://dev.azure.com/acme"
GIT = f"{ORG}/live%20infra/_apis/git/repositories/estate"
THREADS = f"{GIT}/pullRequests/7/threads"
BB = "https://api.bitbucket.org/2.0/repositories/acme/live"
NOTES = f"{BB}/pullrequests/7/comments"


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("emissiongate.tools.scm.rest.time.sleep", lambda _s: None)


def azure() -> Azure:
    return Azure("test-token-not-real", "live infra/estate", ORG)


def bitbucket() -> Bitbucket:
    return Bitbucket("test-token-not-real", "acme/live")


# --- a comment that accepts ---------------------------------------------------------------------


def by(*people: str) -> Fits:
    return lambda who, _why: who in people


def said(text: str = YES, author: str = ALICE, changed: bool = False) -> Comment:
    return Comment("/x", author, text, changed)


@pytest.mark.parametrize("text", [YES, f"`{LABEL}` `{HEAD}`: {WHY}", f" {LABEL}\n{HEAD} - {WHY}\n"])
def test_ways_to_accept(text: str) -> None:
    assert accepted([said(text)], LABEL, HEAD, by(ALICE)) == (ALICE, WHY)


@pytest.mark.parametrize(
    "comment",
    [
        said(f"{HEAD} {WHY}"),  # a comment about a commit is not an acceptance
        said(f"{LABEL} {WHY}"),
        said(f"{LABEL} {OLD} {WHY}"),  # of an earlier push
        said(f"{LABEL} {HEAD[:12]} {WHY}"),  # another commit can be made to begin so
        said(f"{LABEL} {HEAD}"),
        said(f"To accept, write: {YES}"),
        said(f"> {YES}"),
        said(changed=True),
    ],
)
def test_what_does_not_accept(comment: Comment) -> None:
    assert accepted([comment], LABEL, HEAD, by(ALICE)) == (None, None)


def test_nobody_can_get_in_the_way_of_somebody_who_may() -> None:
    assert accepted([said(), said(author=BOB)], LABEL, HEAD, by(ALICE)) == (ALICE, WHY)
    # Without one who may, the answer says who tried, so that the comment can say why it is no yes.
    assert accepted([said(author=BOB)], LABEL, HEAD, by(ALICE)) == (BOB, WHY)


def test_one_who_may_not_accept_this_one_does_not_hide_one_who_may() -> None:
    """Both are named, and the policy asks for a ticket or for somebody else than the author."""
    good, late = said(f"{YES} OPS-1"), said(author=BOB)
    fits = by(ALICE)
    assert accepted([good, late], LABEL, HEAD, fits) == (ALICE, f"{WHY} OPS-1")
    assert accepted([good, said()], LABEL, HEAD, lambda _who, why: "OPS" in why)[1] != WHY


# --- Azure DevOps -------------------------------------------------------------------------------


def _thread(id_: int, text: str, author: str = ALICE, **more: object) -> dict:
    at = "2026-12-29T10:00:00.123Z"
    comment = {
        "id": 1,
        "author": {"id": author},
        "content": text,
        "commentType": "text",
        "publishedDate": at,
        "lastContentUpdatedDate": at,
    }
    return {"id": id_, "comments": [comment | more]}


def _azure_pull(**changed: object) -> dict:
    return {
        "pullRequestId": 7,
        "status": "active",
        "targetRefName": "refs/heads/main",
        "lastMergeSourceCommit": {"commitId": HEAD},
        "createdBy": {"id": BOB},
    } | changed


@respx.mock
def test_azure_says_which_commits_are_meant() -> None:
    respx.get(f"{GIT}/pullRequests/7").respond(json=_azure_pull())
    pull = azure().pull(7)
    assert (pull.open, pull.head_sha, pull.base_ref, pull.author) == (True, HEAD, "main", BOB)
    refs = [
        {"name": "refs/heads/main2", "objectId": OLD},
        {"name": "refs/heads/main", "objectId": HEAD},
    ]
    asked = respx.get(f"{GIT}/refs").respond(json={"value": refs})
    assert azure().tip("main") == HEAD
    assert dict(asked.calls[0].request.url.params) == {"api-version": "7.1", "filter": "heads/main"}


@respx.mock
def test_azure_reads_the_comments_of_people_as_they_were_written() -> None:
    later = "2026-12-29T11:00:00Z"
    threads = [
        _thread(1, YES),
        _thread(2, YES, BOB, lastContentUpdatedDate=later),
        _thread(3, YES, BOB, commentType="system"),
        _thread(4, YES, BOB, isDeleted=True),
    ]
    respx.get(THREADS).respond(json={"value": threads})
    assert azure().acceptance(7, LABEL, HEAD, by(ALICE, BOB)) == (ALICE, WHY)


@pytest.mark.parametrize("answer", [httpx.Response(403), httpx.Response(203, text="<html>")])
@respx.mock
def test_an_answer_that_is_none_is_an_error(answer: httpx.Response) -> None:
    respx.get(THREADS).mock(return_value=answer)  # 203: a page to sign in
    respx.get(NOTES).mock(return_value=answer)
    for scm in (azure(), bitbucket()):
        with pytest.raises(ScmError):
            scm.acceptance(7, LABEL, HEAD, by(ALICE))


@respx.mock
def test_azure_keeps_one_comment_of_ours_and_touches_no_other() -> None:
    respx.post(THREADS).respond(json=_thread(9, "", BOT))
    ours, theirs = _thread(3, f"{MARKER}\nold", BOT), _thread(4, f"{MARKER}\nfake", BOB)
    respx.get(THREADS).respond(json={"value": [ours, theirs, _thread(9, f"{MARKER}\nnew", BOT)]})
    gone = respx.delete(f"{THREADS}/3/comments/1").respond(200)
    url = azure().upsert_comment(7, f"{MARKER}\nnew")
    assert gone.call_count == 1  # respx fails on any other request
    assert url == f"{ORG}/live%20infra/_git/estate/pullrequest/7?discussionId=9"


@respx.mock
def test_the_new_comment_counts_if_an_old_one_cannot_be_removed() -> None:
    respx.post(THREADS).respond(json=_thread(9, "", BOT))
    respx.get(THREADS).respond(json={"value": [_thread(3, f"{MARKER}\nold", BOT)]})
    respx.delete(f"{THREADS}/3/comments/1").respond(403)
    assert azure().upsert_comment(7, f"{MARKER}\nnew").endswith("=9")


# --- Bitbucket ----------------------------------------------------------------------------------


def _note(id_: int, text: str, author: str = ALICE, **more: object) -> dict:
    return {
        "id": id_,
        "user": {"uuid": f"{{{author}}}"},
        "content": {"raw": text},
        "created_on": "2026-12-29T10:00:00.100000+00:00",
        "updated_on": "2026-12-29T10:00:00.103000+00:00",
    } | more


@respx.mock
def test_bitbucket_says_which_commits_are_meant() -> None:
    item = {
        "id": 7,
        "state": "OPEN",
        "source": {"commit": {"hash": HEAD[:12]}},
        "destination": {"branch": {"name": "main"}},
        "author": {"uuid": f"{{{BOB}}}"},
    }
    respx.get(f"{BB}/pullrequests/7").respond(json=item)
    commit = respx.get(f"{BB}/commit/{HEAD[:12]}").respond(json={"hash": HEAD})
    pull = bitbucket().pull(7)
    assert (pull.open, pull.head_sha, pull.base_ref, pull.author) == (True, HEAD, "main", BOB)
    commit.respond(json={"hash": OLD})
    with pytest.raises(ScmError):
        bitbucket().pull(7)
    respx.get(f"{BB}/refs/branches/release%2F1").respond(json={"target": {"hash": HEAD}})
    assert bitbucket().tip("release/1") == HEAD


@respx.mock
def test_bitbucket_reads_every_page() -> None:
    first = {"values": [_note(1, YES, BOB, updated_on="2026-12-29T10:05:00+00:00")], "next": "x"}
    last = {"values": [_note(2, YES), _note(3, YES, BOB, deleted=True)]}
    respx.get(NOTES, params={"page": 1}).respond(json=first)
    respx.get(NOTES, params={"page": 2}).respond(json=last)
    assert bitbucket().acceptance(7, LABEL, HEAD, by(ALICE, BOB)) == (ALICE, WHY)


@respx.mock
def test_bitbucket_gets_no_html_and_keeps_one_comment_of_ours() -> None:
    new = respx.post(NOTES).respond(json=_note(9, "", BOT))
    notes = [
        _note(3, f"{HIDDEN}\nold", BOT),
        _note(4, f"{HIDDEN}\nfake", BOB),
        _note(9, HIDDEN, BOT),
    ]
    respx.get(NOTES).respond(json={"values": notes})
    gone = respx.delete(f"{NOTES}/3").respond(204)
    body = f"{MARKER}\n## x\n<details><summary>diff</summary>\n\ny\n</details>\n"
    body += "<sub>&lt;b&gt; <span>$</span></sub>"
    assert bitbucket().upsert_comment(7, body).endswith("/acme/live/pull-requests/7#comment-9")
    sent = json.loads(new.calls[0].request.content)["content"]["raw"]
    assert sent.startswith(f"{HIDDEN}\n\n## x") and "<" not in sent and "&lt;b&gt; $" in sent
    assert gone.call_count == 1


@respx.mock
def test_a_comment_whose_answer_was_lost_is_not_left_twice() -> None:
    answers = [httpx.ReadTimeout("x"), httpx.Response(200, json=_note(9, "", BOT))]
    respx.post(NOTES).mock(side_effect=answers)
    respx.get(NOTES).respond(json={"values": [_note(8, HIDDEN, BOT), _note(9, HIDDEN, BOT)]})
    gone = respx.delete(f"{NOTES}/8").respond(204)
    bitbucket().upsert_comment(7, f"{MARKER}\nnew")
    assert gone.called


# --- the token ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://dev.azure.com/acme",
        "https://dev.azure.com",
        "https://x@dev.azure.com/acme",
        "https://dev.azure.com/acme?x=1",
        "https://dev.azure.com/../acme",
    ],
)
def test_the_token_goes_only_to_an_organisation_by_https(url: str) -> None:
    with pytest.raises(ScmError):
        Azure("test-token-not-real", "p/r", url)


@respx.mock
def test_the_token_of_the_job_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", "test-token-not-real")
    route = respx.get(f"{ORG}/p/_apis/git/repositories/r/pullRequests/7").respond(
        json=_azure_pull()
    )
    connect_azure("p/r", ORG).pull(7)
    assert route.calls[0].request.headers["authorization"] == "Bearer test-token-not-real"


@pytest.mark.parametrize("repo", ["live", "a/b/c", "/x", "x/"])
def test_a_repository_has_two_parts(repo: str) -> None:
    for make in (lambda: Azure("t", repo, ORG), lambda: Bitbucket("t", repo)):
        with pytest.raises(ScmError, match="the repository is given as"):
            make()
