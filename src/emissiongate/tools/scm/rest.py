"""Requests to a code host's REST API, the same for every platform (ADR-0060).

An adapter says what is asked, how the token is sent and what a limit looks like. Here is when a
request may be repeated, how long a run may wait, and that no error ever quotes the token.
"""

from __future__ import annotations

import functools
import random
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from emissiongate.contracts import Platform
from emissiongate.tools.scm import ScmError, Why

TOKEN = re.compile(r"[!-~]+")  # what a header may hold; an error about it would quote the token
MAX_PAGES = 1000  # stops a server that never ends a list; no real one is this long
TRIES = 4
PAUSE_S = 1.5  # before the second try; twice as long before each one after it
LIMIT_PAUSE_S = 60.0  # GitHub's advice for a limit that does not say how long it lasts
MAX_WAIT_S = 240.0  # all the waiting of one run; the example workflow's job has 15 minutes
MAX_REDIRECTS = 3


class Unsure(ScmError):
    """A write got no answer. It may have been done, so it must not simply be sent again."""


def understood[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    """An answer without what the documentation promises is an error like any other."""

    @functools.wraps(method)
    def call(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return method(*args, **kwargs)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ScmError(
                f"{method.__name__}: the platform's answer is not what it should be "
                f"({type(exc).__name__})",
                code="unexpected_answer",
            ) from None  # its text can quote the answer

    return call


def said(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError
    return value


def seconds(value: str) -> float | None:
    """A header that holds a whole number, or None."""
    return float(value) if value.isascii() and value.isdigit() else None


def until(value: str) -> float | None:
    """How long it is until the time in a header, in seconds since 1970."""
    then = seconds(value)
    return None if then is None else max(then - time.time(), 0.0) + 1.0


class Rest:
    """Requests to one repository's API, without any of its own: the adapters say what is asked."""

    kind: Platform
    platform: str  # its name, in errors
    address: re.Pattern[str]  # what the API's address may look like: the token goes there

    def __init__(self, tokens: dict[str, str], repo: str, api_url: str, headers: dict) -> None:
        """`tokens` by the name of the variable that each is in. The first one is needed."""
        first = next(iter(tokens))
        if not tokens[first]:
            raise ScmError(f"{first} is not set in this process's environment")
        for name, value in tokens.items():
            if value and not TOKEN.fullmatch(value):
                raise ScmError(f"{name} has a space or a line break in it; store it again without")
        if not self.address.fullmatch(api_url):
            raise ScmError(
                f"the {self.platform} API address must be https, without a user or a query"
            )
        self.repo = repo
        self._seen: dict[tuple, tuple[str, httpx.Response]] = {}  # answers by request, with ETag
        self.usage: dict[str, float] = dict.fromkeys(
            ("requests", "unchanged", "retries", "rate_limited", "waited_s"), 0
        )
        self._client = httpx.Client(
            base_url=api_url, timeout=15.0, headers=headers | {"User-Agent": "emissiongate-gate"}
        )

    def _limit(self, resp: httpx.Response) -> float | None:
        """How long to wait before asking again, if this answer says that we asked too often."""
        raise NotImplementedError

    def _wait(self, seconds: float, what: str, status: int | None, code: Why) -> None:
        """Pause, a little longer than asked so that many jobs do not come back together."""
        seconds += random.uniform(0.0, min(seconds, 10.0) / 2)  # noqa: S311 not a secret
        if self.usage["waited_s"] + seconds > MAX_WAIT_S:
            raise ScmError(
                f"{what}: the next try would be in {seconds:.0f} s, longer than this run waits",
                status,
                code,
            )
        time.sleep(seconds)
        self.usage["waited_s"] += seconds
        self.usage["retries"] += 1

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """One request, repeated where that is safe (ADR-0060). A read, and an update that says the
        same again, are. For a POST or a PUT without an answer `Unsure` is raised: the caller looks
        first."""
        what, hops, tried = f"{method} {path}", 0, 0
        headers = kwargs.pop("headers", None) or {}
        key = (path, str(kwargs.get("params")), "Authorization" in headers)
        known = self._seen.get(key) if method == "GET" else None
        if known:
            headers = headers | {"If-None-Match": known[0]}
        while True:
            tried += 1
            self.usage["requests"] += 1
            try:
                resp = self._client.request(method, path, headers=headers, **kwargs)
            except httpx.HTTPError as exc:  # its text can quote a header, and so a token
                sent = not isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
                problem = ScmError(f"{what}: {type(exc).__name__}", None, "unavailable")
            else:
                status, sent = resp.status_code, True
                if status == 304 and known:
                    self.usage["unchanged"] += 1
                    return known[1]
                if status < 300:
                    if method == "GET" and (etag := resp.headers.get("etag")):
                        self._seen[key] = (etag, resp)
                    return resp
                if status < 400:
                    path, hops = self._moved(resp, what, hops + 1), hops + 1
                    if method != "GET":
                        raise ScmError(f"{what}: HTTP {status}, it has moved", status)
                    if httpx.URL(path).query:  # what we asked for is part of the new address
                        kwargs.pop("params", None)
                    continue
                pause = self._limit(resp)
                if pause is not None:  # it was refused, so a write may be sent again as well
                    self.usage["rate_limited"] += 1
                    problem = ScmError(
                        f"{what}: {self.platform}'s rate limit", status, "rate_limited"
                    )
                    if tried >= TRIES:
                        raise problem
                    self._wait(pause, str(problem), status, "rate_limited")
                    continue
                if status < 500:
                    raise ScmError(f"{what}: HTTP {status} {resp.text[:200]}", status)
                problem = ScmError(f"{what}: HTTP {status}", status, "unavailable")
            if method in ("POST", "PUT") and sent:
                raise Unsure(str(problem), problem.status, "unavailable")
            if tried >= TRIES:
                raise problem
            self._wait(PAUSE_S * 2 ** (tried - 1), str(problem), problem.status, "unavailable")

    def _moved(self, resp: httpx.Response, what: str, hops: int) -> str:
        """Where a redirect leads, on the same host: the token goes there."""
        here, there = resp.request.url, resp.headers.get("location", "")
        target = here.join(there) if there else here
        if (
            hops > MAX_REDIRECTS
            or not there
            or (target.scheme, target.netloc)
            != (
                here.scheme,
                here.netloc,
            )
        ):
            raise ScmError(
                f"{what}: HTTP {resp.status_code}, and it does not say where on {self.platform}"
            )
        return str(target)

    def _paged(self, path: str) -> list[dict]:
        """Every item of a list. An answer cut short could hide the one that matters."""
        out: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            resp = self._request("GET", path, params={"per_page": 100, "page": page})
            items = resp.json()
            if not isinstance(items, list):
                raise TypeError
            out.extend(items)
            if len(items) < 100 and "next" not in resp.links:
                return out
        raise ScmError(f"GET {path}: more than {MAX_PAGES} pages")
