"""Gate GitHub client: the sticky comment. No network.

Acknowledgement rules (invariant 14, THREAT_MODEL B4) are in tests/security/test_acknowledgement.py.
"""

import httpx
import pytest
import respx

from emissiongate.tools.scm import MARKER, ScmError, connect
from emissiongate.tools.scm.github import GitHub

REPO = "owner/emissiongate-demo-estate"
BASE = f"https://api.github.com/repos/{REPO}"
BOT = {"login": "github-actions[bot]", "type": "Bot"}


def _gh() -> GitHub:
    return GitHub("test-token-not-real", REPO)


@respx.mock
def test_upsert_patches_the_sticky_comment() -> None:
    respx.get("https://api.github.com/user").mock(return_value=httpx.Response(403, json={}))
    respx.get(f"{BASE}/issues/7/comments").mock(
        return_value=httpx.Response(200, json=[{"id": 42, "body": f"{MARKER}\nold", "user": BOT}])
    )
    patch = respx.patch(f"{BASE}/issues/comments/42").mock(
        return_value=httpx.Response(200, json={"html_url": "https://example.invalid/c/42"})
    )
    url = _gh().upsert_comment(7, f"{MARKER}\nnew")
    assert patch.called and url.endswith("/42")


@respx.mock
def test_upsert_posts_when_no_sticky_comment() -> None:
    respx.get(f"{BASE}/issues/7/comments").mock(return_value=httpx.Response(200, json=[]))
    post = respx.post(f"{BASE}/issues/7/comments").mock(
        return_value=httpx.Response(201, json={"html_url": "https://example.invalid/c/1"})
    )
    _gh().upsert_comment(7, f"{MARKER}\nnew")
    assert post.called


@respx.mock
def test_upsert_with_a_personal_token_reuses_only_its_own_comment() -> None:
    respx.get("https://api.github.com/user").mock(
        return_value=httpx.Response(200, json={"login": "me"})
    )
    theirs = {"id": 1, "body": f"{MARKER}\n", "user": {"login": "you", "type": "User"}}
    mine = {"id": 2, "body": f"{MARKER}\n", "user": {"login": "me", "type": "User"}}
    respx.get(f"{BASE}/issues/7/comments").mock(
        return_value=httpx.Response(200, json=[theirs, mine])
    )
    patch = respx.patch(f"{BASE}/issues/comments/2").mock(
        return_value=httpx.Response(200, json={"html_url": "https://example.invalid/c/2"})
    )
    _gh().upsert_comment(7, f"{MARKER}\nnew")
    assert patch.called


@respx.mock
def test_an_app_knows_its_comment_by_its_id() -> None:
    app = {"performed_via_github_app": {"id": 77}, "body": f"{MARKER}\n"}
    person = app | {"id": 1, "user": {"login": "you", "type": "User"}}  # may edit it later
    other = app | {"id": 2, "user": BOT, "performed_via_github_app": {"id": 78}}
    ours = app | {"id": 3, "user": {"login": "carbon[bot]", "type": "Bot"}}
    respx.get(f"{BASE}/issues/7/comments").respond(json=[person, other, ours])
    patch = respx.patch(f"{BASE}/issues/comments/3").respond(json={"html_url": "https://x.invalid"})
    GitHub("test-token-not-real", REPO, app_id="77").upsert_comment(7, f"{MARKER}\nnew")
    assert patch.called


@respx.mock
def test_unknown_own_login_fails_instead_of_guessing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("emissiongate.tools.scm.rest.time.sleep", lambda _s: None)
    respx.get("https://api.github.com/user").mock(return_value=httpx.Response(502))
    respx.get(f"{BASE}/issues/7/comments").mock(
        return_value=httpx.Response(200, json=[{"id": 42, "body": MARKER, "user": BOT}])
    )
    with pytest.raises(ScmError):
        _gh().upsert_comment(7, f"{MARKER}\nnew")


def test_comment_without_marker_is_refused() -> None:
    with pytest.raises(ScmError):
        _gh().upsert_comment(7, "no marker")


def test_missing_token_fails_loudly() -> None:
    with pytest.raises(ScmError):
        GitHub("", REPO)


@respx.mock
def test_a_list_is_read_to_its_end() -> None:
    """The label that asks for an acceptance can be on any page; ten were not enough for all."""
    names = [{"name": f"l{i}"} for i in range(1250)]

    def page(request: httpx.Request) -> httpx.Response:
        end = int(request.url.params["page"]) * 100
        return httpx.Response(200, json=names[end - 100 : end])

    respx.get(f"{BASE}/issues/7/labels").mock(side_effect=page)
    assert len(_gh().labels(7)) == 1250


@respx.mock
def test_a_short_page_with_a_next_link_is_not_the_last() -> None:
    link = {"Link": f'<{BASE}/issues/7/labels?page=2>; rel="next"'}
    respx.get(f"{BASE}/issues/7/labels").mock(
        side_effect=[
            httpx.Response(200, json=[{"name": "a"}], headers=link),
            httpx.Response(200, json=[{"name": "b"}]),
        ]
    )
    assert _gh().labels(7) == ["a", "b"]


@respx.mock
def test_a_list_without_an_end_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("emissiongate.tools.scm.rest.MAX_PAGES", 3)
    respx.get(f"{BASE}/issues/7/labels").mock(
        return_value=httpx.Response(200, json=[{"name": "a"}] * 100)
    )
    with pytest.raises(ScmError, match="more than 3 pages"):
        _gh().labels(7)


@respx.mock
def test_the_api_address_comes_from_the_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "test-token-not-real")
    monkeypatch.setenv("GITHUB_API_URL", "https://ghe.example.com/api/v3")
    doc = {"number": 7, "state": "open", "head": {"sha": "a" * 40}, "base": {"ref": "main"}}
    route = respx.get(f"https://ghe.example.com/api/v3/repos/{REPO}/pulls/7").mock(
        return_value=httpx.Response(200, json=doc)
    )
    pull = connect(REPO).pull(7)
    assert route.called and pull.open and pull.changed_files is None and pull.author == ""
