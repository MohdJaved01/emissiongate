"""GitHub is slow, limits us, fails halfway or answers with nonsense (ADR-0060). No network: respx.
The clock is a stand-in, so nothing here waits."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from emissiongate.tools.scm import MARKER, ScmError
from emissiongate.tools.scm import rest as module
from emissiongate.tools.scm.github import GitHub
from emissiongate.tools.scm.rest import MAX_WAIT_S

API = "https://api.github.com/repos/o/r"
PULL = {"number": 7, "state": "open", "head": {"sha": "a" * 40}, "base": {"ref": "main"}}
BODY = f"{MARKER}\nnew"
OK = httpx.Response(200, json=PULL)
COMMENT = {"id": 5, "body": f"{MARKER}\nold", "user": {"login": "github-actions[bot]"}}


class Clock:
    def __init__(self) -> None:
        self.now, self.slept = 1_800_000_000.0, []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(module, "time", found)
    monkeypatch.setattr(module.random, "uniform", lambda low, high: high)
    return found


@pytest.fixture
def gh(clock: Clock) -> GitHub:
    return GitHub("test-token-not-real", "o/r")


def limited(status: int = 403, body: str = "nothing", **headers: str) -> httpx.Response:
    named = {k.replace("_", "-"): v for k, v in headers.items()}
    return httpx.Response(status, json={"message": body}, headers=named)


@respx.mock
def test_retry_after_is_obeyed(gh: GitHub, clock: Clock) -> None:
    respx.get(f"{API}/pulls/7").mock(side_effect=[limited(429, retry_after="17"), OK])
    assert gh.pull(7).number == 7
    assert sum(clock.slept) >= 17 and gh.usage["waited_s"] == sum(clock.slept)


@respx.mock
def test_a_spent_primary_limit_waits_for_its_reset(gh: GitHub, clock: Clock) -> None:
    reset = str(int(clock.now) + 40)
    first = limited(403, x_ratelimit_remaining="0", x_ratelimit_reset=reset)
    respx.get(f"{API}/pulls/7").mock(side_effect=[first, OK])
    assert gh.pull(7).number == 7 and clock.now >= int(reset)


@respx.mock
def test_a_secondary_limit_without_a_time_waits_a_minute(gh: GitHub, clock: Clock) -> None:
    first = limited(403, "You have exceeded a secondary rate limit. Please wait a few minutes")
    respx.get(f"{API}/pulls/7").mock(side_effect=[first, OK])
    assert gh.pull(7).number == 7 and sum(clock.slept) >= 60


@respx.mock
def test_a_limit_that_outlasts_the_job_is_an_error_at_once(gh: GitHub, clock: Clock) -> None:
    far = str(int(clock.now) + int(MAX_WAIT_S) + 60)
    route = respx.get(f"{API}/pulls/7").mock(
        return_value=limited(403, x_ratelimit_remaining="0", x_ratelimit_reset=far)
    )
    with pytest.raises(ScmError, match="limit") as exc:
        gh.pull(7)
    assert exc.value.code == "rate_limited" and route.call_count == 1 and clock.slept == []


@respx.mock
def test_all_waiting_of_a_run_has_one_limit(gh: GitHub, clock: Clock) -> None:
    respx.get(f"{API}/pulls/7").mock(return_value=limited(429, retry_after="50"))
    with pytest.raises(ScmError):
        gh.pull(7)
    with pytest.raises(ScmError):
        gh.pull(7)
    assert sum(clock.slept) <= MAX_WAIT_S


@respx.mock
def test_a_403_that_is_no_limit_is_not_repeated(gh: GitHub, clock: Clock) -> None:
    route = respx.get(f"{API}/pulls/7").mock(
        return_value=limited(403, "Resource not accessible by integration", retry_after="soon")
    )
    with pytest.raises(ScmError) as exc:
        gh.pull(7)
    assert (exc.value.status, exc.value.code) == (403, "refused")
    assert route.call_count == 1 and clock.slept == []


@respx.mock
@pytest.mark.parametrize("broken", [httpx.Response(502), httpx.ReadTimeout("x")])
def test_a_read_is_repeated_with_growing_pauses(gh: GitHub, clock: Clock, broken) -> None:
    respx.get(f"{API}/pulls/7").mock(side_effect=[broken, broken, OK])
    assert gh.pull(7).number == 7
    assert len(clock.slept) == 2 and clock.slept[0] < clock.slept[1]
    assert gh.usage["retries"] == 2


@respx.mock
def test_an_outage_is_an_error_with_its_own_code(gh: GitHub) -> None:
    respx.get(f"{API}/pulls/7").mock(return_value=httpx.Response(503))
    with pytest.raises(ScmError) as exc:
        gh.pull(7)
    assert (exc.value.status, exc.value.code) == (503, "unavailable")


@respx.mock
@pytest.mark.parametrize("lost", [httpx.ReadTimeout("x"), httpx.Response(502)])
def test_a_comment_whose_answer_got_lost_is_not_posted_twice(gh: GitHub, lost) -> None:
    """It was written, but we do not know that. Looking again finds it."""
    respx.get("https://api.github.com/user").mock(return_value=httpx.Response(403, json={}))
    respx.get(f"{API}/issues/7/comments").mock(
        side_effect=[httpx.Response(200, json=[]), httpx.Response(200, json=[COMMENT])]
    )
    post = respx.post(f"{API}/issues/7/comments").mock(side_effect=[lost])
    patch = respx.patch(f"{API}/issues/comments/5").mock(
        return_value=httpx.Response(200, json={"html_url": "https://x/5"})
    )
    assert gh.upsert_comment(7, BODY) == "https://x/5"
    assert (post.call_count, patch.call_count) == (1, 1)


@respx.mock
def test_a_comment_that_was_not_written_is_posted_again(gh: GitHub) -> None:
    respx.get(f"{API}/issues/7/comments").mock(return_value=httpx.Response(200, json=[]))
    post = respx.post(f"{API}/issues/7/comments").mock(
        side_effect=[httpx.Response(500), httpx.Response(201, json={"html_url": "https://x/6"})]
    )
    assert gh.upsert_comment(7, BODY) == "https://x/6" and post.call_count == 2


def _check(gh: GitHub) -> str:
    return gh.set_check("a" * 40, "EmissionGate / carbon", "success", "t", "s", run_id="run-1")


@respx.mock
def test_a_check_whose_answer_got_lost_is_not_set_twice(gh: GitHub) -> None:
    post = respx.post(f"{API}/check-runs").mock(side_effect=[httpx.ReadTimeout("x")])
    there = [
        {"external_id": "run-0", "html_url": "https://x/other"},
        {"external_id": "run-1", "html_url": "https://x/ours"},
    ]
    respx.get(f"{API}/commits/{'a' * 40}/check-runs").mock(
        return_value=httpx.Response(200, json={"total_count": 2, "check_runs": there})
    )
    assert _check(gh) == "https://x/ours" and post.call_count == 1
    assert json.loads(post.calls[0].request.content)["external_id"] == "run-1"


@respx.mock
def test_a_check_that_was_not_set_is_set_again(gh: GitHub) -> None:
    post = respx.post(f"{API}/check-runs").mock(
        side_effect=[httpx.Response(502), httpx.Response(201, json={"html_url": "https://x/1"})]
    )
    respx.get(f"{API}/commits/{'a' * 40}/check-runs").mock(
        return_value=httpx.Response(200, json={"total_count": 0, "check_runs": []})
    )
    assert _check(gh) == "https://x/1" and post.call_count == 2


@respx.mock
def test_an_unchanged_answer_costs_nothing(gh: GitHub) -> None:
    """GitHub does not count a 304 (its best practices)."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, json=PULL, headers={"etag": '"v1"'})

    respx.get(f"{API}/pulls/7").mock(side_effect=answer)
    assert gh.pull(7) == gh.pull(7) and gh.usage["unchanged"] == 1


@respx.mock
@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="<html>maintenance</html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"number": "seven"}),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"number": 7}),  # would read as a newer push
        httpx.Response(200, json=PULL | {"head": {"sha": None}}),
        httpx.Response(200, json={k: v for k, v in PULL.items() if k != "state"}),  # as closed
        httpx.Response(204),
    ],
)
def test_an_answer_that_makes_no_sense_is_an_error(gh: GitHub, answer: httpx.Response) -> None:
    respx.get(f"{API}/pulls/7").mock(return_value=answer)
    with pytest.raises(ScmError) as exc:
        gh.pull(7)
    assert exc.value.code == "unexpected_answer"


@respx.mock
@pytest.mark.parametrize("items", [{"message": "x"}, ["x"], [{"no": "name"}], [None]])
def test_a_list_that_makes_no_sense_is_an_error(gh: GitHub, items: object) -> None:
    respx.get(f"{API}/issues/7/labels").mock(return_value=httpx.Response(200, json=items))
    with pytest.raises(ScmError) as exc:
        gh.labels(7)
    assert exc.value.code == "unexpected_answer"


@respx.mock
def test_a_redirect_is_followed_on_the_same_host_only(gh: GitHub) -> None:
    """The token goes with it."""
    there = "https://api.github.com/repositories/1/pulls/7"
    respx.get(f"{API}/pulls/7").mock(return_value=httpx.Response(301, headers={"location": there}))
    respx.get(there).mock(return_value=OK)
    assert gh.pull(7).number == 7
    other = respx.get("https://example.invalid/pulls/7").mock(return_value=OK)
    respx.get(f"{API}/pulls/7").mock(
        return_value=httpx.Response(302, headers={"location": "https://example.invalid/pulls/7"})
    )
    with pytest.raises(ScmError):
        gh.pull(7)
    assert not other.called


@respx.mock
def test_a_limit_is_not_taken_for_the_actions_token(gh: GitHub, clock: Clock) -> None:
    """Guessing the account would post a second comment."""
    far = str(int(clock.now) + 100_000)
    limit = limited(403, x_ratelimit_remaining="0", x_ratelimit_reset=far)
    respx.get("https://api.github.com/user").mock(return_value=limit)
    respx.get(f"{API}/issues/7/comments").mock(return_value=httpx.Response(200, json=[COMMENT]))
    post = respx.post(f"{API}/issues/7/comments").mock(return_value=httpx.Response(201, json={}))
    with pytest.raises(ScmError, match="limit"):
        gh.upsert_comment(7, BODY)
    assert not post.called
