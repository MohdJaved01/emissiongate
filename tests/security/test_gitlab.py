"""GitLab: who may accept, what we write, and where the token goes (ADR-0072). No network: respx."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from emissiongate.report.sanitize import ZWSP, text
from emissiongate.tools.scm import MARKER, ScmError, connect_gitlab
from emissiongate.tools.scm.gitlab import GitLab

SITE = "https://gitlab.com/api/v4"
API = f"{SITE}/projects/acme%2Finfra%2Flive"
MR = f"{API}/merge_requests/7"
HEAD, OLD = "a1b2c3d4" * 5, "b" * 40
LABEL = "eg/carbon-accepted"
ALICE, MALLORY, BOT = 11, 12, 99
WHY = "Needed for the launch in May"


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("emissiongate.tools.scm.rest.time.sleep", lambda _s: None)


def gl() -> GitLab:
    return GitLab("test-token-not-real", "acme/infra/live", SITE)


def merge_request(**changed: object) -> dict:
    return {
        "iid": 7,
        "state": "opened",
        "sha": HEAD,
        "target_branch": "main",
        "author": {"id": MALLORY, "username": "mallory"},
        "labels": [LABEL],
        "web_url": "https://gitlab.com/acme/infra/live/-/merge_requests/7",
    } | changed


def event(id_: int = 1, user: int = ALICE, name: str | None = LABEL, action: str = "add") -> dict:
    label = {"name": name} if name else None
    return {"id": id_, "action": action, "label": label, "user": {"id": user, "username": "alice"}}


def note(body: str = f"{HEAD} {WHY}", user: int = ALICE, id_: int = 5, **more: object) -> dict:
    times = {"created_at": "2026-12-29T10:00:00.000Z", "updated_at": "2026-12-29T10:00:00.000Z"}
    return {"id": id_, "body": body, "system": False, "author": {"id": user}} | times | more


def mock(
    item: dict | None = None,
    events: list | None = None,
    notes: list | None = None,
    level: int = 30,
    state: str = "active",
    user: dict | None = None,
) -> None:
    respx.get(MR).respond(json=item or merge_request())
    respx.get(f"{MR}/resource_label_events").respond(json=[event()] if events is None else events)
    respx.get(f"{MR}/notes").respond(json=[note()] if notes is None else notes)
    respx.get(f"{SITE}/users/{ALICE}").respond(json={"bot": False} if user is None else user)
    respx.get(f"{API}/members/all/{ALICE}").respond(json={"access_level": level, "state": state})


def accepted() -> tuple[str | None, str | None]:
    return gl().acceptance(7, LABEL, HEAD)


@respx.mock
def test_a_developer_accepts_with_the_label_and_a_comment_that_names_the_commit() -> None:
    mock()
    assert accepted() == ("alice", WHY)


@pytest.mark.parametrize("body", [f"`{HEAD}`: {WHY}", f"  {HEAD} - {WHY}\n", f"{HEAD},\n{WHY}"])
@respx.mock
def test_ways_to_write_the_comment(body: str) -> None:
    mock(notes=[note(body)])
    assert accepted() == ("alice", WHY)


@pytest.mark.parametrize(
    "body",
    [
        WHY,  # no commit
        f"{OLD} {WHY}",  # the commit before
        f"{HEAD[:12]} {WHY}",  # another commit can be made to begin so
        f"{HEAD[:7]} {WHY}",  # too short to be sure
        f"{HEAD}f {WHY}",  # another commit
        HEAD,  # no reason
        f"{HEAD} \n ",
        f"Not {HEAD} {WHY}",
    ],
)
@respx.mock
def test_a_comment_that_does_not_name_this_commit_and_a_reason_accepts_nothing(body: str) -> None:
    mock(notes=[note(body)])
    assert accepted() == (None, None)


@respx.mock
def test_an_acceptance_does_not_carry_over_to_a_later_push() -> None:
    mock(item=merge_request(sha=OLD))
    assert accepted() == (None, None)  # the merge request has moved on
    assert gl().acceptance(7, LABEL, OLD) == (None, None)  # and the comment names the old commit


@pytest.mark.parametrize(
    "changed",
    [
        {"item": merge_request(labels=[])},  # the label was taken away
        {"events": []},
        {"events": [event(name=None)]},  # a label that has been deleted
        {"events": [event(2, MALLORY), event(1)]},  # someone else added it last, in any order
        {"events": [event() | {"user": None}]},
        {"notes": [note(user=MALLORY)]},  # the label and the reason of two people
        {"notes": [note(system=True)]},
        {"notes": [note(updated_at="2026-12-29T11:00:00.000Z")]},  # by someone else, perhaps
        {"notes": [note(internal=True)]},  # it would become public
        {"level": 25},  # may not push
        {"state": "awaiting"},
        {"user": {"bot": True}},
    ],
)
@respx.mock
def test_what_is_not_an_acceptance(changed: dict) -> None:
    mock(**changed)
    assert accepted() == (None, None)


@respx.mock
def test_somebody_who_is_no_member_cannot_accept() -> None:
    mock()
    respx.get(f"{API}/members/all/{ALICE}").respond(404)
    assert accepted() == (None, None)


@pytest.mark.parametrize("path", [MR, f"{MR}/notes", f"{API}/members/all/{ALICE}"])
@respx.mock
def test_an_error_is_never_a_no_or_a_yes(path: str) -> None:
    mock()
    respx.get(path).respond(403)
    with pytest.raises(ScmError):
        accepted()


@respx.mock
def test_a_server_that_does_not_say_who_is_a_bot_is_not_trusted() -> None:
    mock(user={"id": ALICE})
    with pytest.raises(ScmError) as caught:
        accepted()
    assert caught.value.code == "unexpected_answer"


@respx.mock
def test_a_team_is_a_group_below_the_projects_top_group() -> None:
    respx.get(f"{SITE}/users", params={"username": "alice"}).respond(
        json=[{"id": ALICE, "username": "Alice"}]
    )
    group = respx.get(f"{SITE}/groups/acme%2Fplatform/members/{ALICE}")
    group.respond(json={"state": "active"})
    assert gl().member("platform", "alice") is True
    group.respond(404)
    respx.get(f"{SITE}/groups/acme%2Fplatform/members/all/{ALICE}").respond(  # of `acme` only
        json={"state": "active"}
    )
    assert gl().member("platform", "alice") is False


# --- the comment --------------------------------------------------------------------------------


def _writes(notes: list) -> tuple[respx.Route, respx.Route]:
    mock(notes=notes)
    respx.get(f"{SITE}/user").respond(json={"id": BOT})
    new = respx.post(f"{MR}/notes").respond(json={"id": 6})
    return new, respx.put(url__regex=rf"{MR}/notes/\d+").respond(json={"id": 5})


@respx.mock
def test_the_gate_updates_only_its_own_comment() -> None:
    planted = note(f"{MARKER}\nold", user=MALLORY, id_=4)
    new, old = _writes([planted])
    url = gl().upsert_comment(7, f"{MARKER}\nnew")
    assert new.call_count == 1 and not old.called and url.endswith("/merge_requests/7#note_6")
    respx.get(f"{MR}/notes").respond(json=[planted, note(f"{MARKER}\nold", user=BOT)])
    gl().upsert_comment(7, f"{MARKER}\nnew")
    assert new.call_count == 1 and str(old.calls[0].request.url).endswith("/notes/5")


@respx.mock
def test_no_line_of_the_comment_is_a_command() -> None:
    """`/merge` at the start of a line would merge, with the rights of our token."""
    new, _ = _writes([])
    gl().upsert_comment(
        7, f"{MARKER}\n/merge\n  /approve\n\t/label ~x\na /b\n```diff\n /close\n```"
    )
    sent = json.loads(new.calls[0].request.content)["body"]
    assert not [line for line in sent.splitlines() if line.strip().startswith("/")]
    assert "\na /b\n" in sent and "&#47;merge" in sent


@respx.mock
def test_a_comment_whose_answer_was_lost_is_not_posted_twice() -> None:
    _, old = _writes([])
    lost = respx.post(f"{MR}/notes").mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get(f"{MR}/notes").mock(
        side_effect=[
            httpx.Response(200, json=[]),
            httpx.Response(200, json=[note(f"{MARKER}\nnew", user=BOT)]),
        ]
    )
    gl().upsert_comment(7, f"{MARKER}\nnew")
    assert lost.call_count == 1 and old.call_count == 1


@pytest.mark.parametrize(
    "typed", ["!12", "&12", "#12", "GL-12", "~bug", '~"a b"', "%v1", '%"a b"', "^alert#1", "@all"]
)
def test_text_links_to_nothing_on_gitlab(typed: str) -> None:
    said = text(typed).replace("\\", "").replace("&amp;", "&")
    assert typed not in said and said.replace(ZWSP, "") == typed


# --- the token ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://gitlab.com/api/v4",
        "https://gitlab.com",
        "https://gitlab.com@evil.example/api/v4",
        "https://evil.example/?x=/api/v4",
        "https://gitlab.com/../api/v4",
    ],
)
def test_the_token_goes_only_to_an_api_by_https(url: str) -> None:
    with pytest.raises(ScmError, match="must be https"):
        GitLab("test-token-not-real", "a/b", url)


@respx.mock
def test_it_goes_there_in_gitlabs_own_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITLAB_TOKEN", "test-token-not-real")
    route = respx.get("https://git.example.com/gitlab/api/v4/projects/a%2Fb/merge_requests/7")
    route.respond(json=merge_request())
    found = connect_gitlab("a/b", "https://git.example.com/gitlab/api/v4").pull(7)
    assert (found.head_sha, found.author, found.open) == (HEAD, "mallory", True)
    assert route.calls[0].request.headers["private-token"] == "test-token-not-real"
    monkeypatch.delenv("GITLAB_TOKEN")
    with pytest.raises(ScmError, match="GITLAB_TOKEN is not set"):
        connect_gitlab("a/b", SITE)


@pytest.mark.parametrize("header", ["retry-after", "ratelimit-reset"])
@respx.mock
def test_gitlabs_limit_is_waited_for(header: str) -> None:
    ok = httpx.Response(200, json=merge_request())
    limited = httpx.Response(429, headers={header: "3"})
    respx.get(MR).mock(side_effect=[limited, ok])
    found = gl()
    assert found.pull(7).number == 7 and found.usage["rate_limited"] == 1
