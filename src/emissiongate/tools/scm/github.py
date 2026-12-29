"""GitHub REST via httpx (ADR-0011), on github.com or GitHub Enterprise.

The gate reads the pull request, labels, reviews, permissions and comments; it writes one sticky
comment and one check run per head commit. It never pushes, approves or merges (AGENTS.md
invariant 14).

The token comes from the environment of the process (GitHub Actions' ephemeral GITHUB_TOKEN, or a
human's terminal). It is never written to a file, log, report or ledger (invariant 13).
"""

from __future__ import annotations

import functools
import random
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx

from emissiongate.tools.scm import (
    CHECK_CONCLUSIONS,
    MARKER,
    MAX_ANNOTATIONS,
    Annotation,
    ChangedFile,
    PullRequest,
    ScmError,
    Why,
)

API = "https://api.github.com"
# github.com, GitHub Enterprise Cloud with data residency (api.NAME.ghe.com), or a server's /api/v3.
API_URL = re.compile(
    r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?(?:/api/v3)?/?"
)
ACTIONS_LOGIN = "github-actions[bot]"
ACK_PERMISSIONS = frozenset({"admin", "maintain", "write"})
ACK_REVIEW_STATES = frozenset({"APPROVED", "COMMENTED"})
TOKEN = re.compile(r"[!-~]+")  # what a header may hold; an error about it would quote the token
MAX_PAGES = 1000  # stops a server that never ends a list; no real one is this long
MAX_FILES = 3000  # GitHub lists no more files of a pull request than this, and does not say so
TRIES = 4
PAUSE_S = 1.5  # before the second try; twice as long before each one after it
LIMIT_PAUSE_S = 60.0  # GitHub's advice for a limit that does not say how long it lasts
MAX_WAIT_S = 240.0  # all the waiting of one run; the example workflow's job has 15 minutes
MAX_REDIRECTS = 3


class Unsure(ScmError):
    """A write got no answer. It may have been done, so it must not simply be sent again."""


def _understood[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    """An answer without what the documentation promises is an error like any other."""

    @functools.wraps(method)
    def call(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return method(*args, **kwargs)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ScmError(
                f"{method.__name__}: GitHub's answer is not what it should be "
                f"({type(exc).__name__})",
                code="unexpected_answer",
            ) from None  # its text can quote the answer

    return call


def _said(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError
    return value


def _limit(resp: httpx.Response) -> float | None:
    """How long to wait before asking again, if this answer says that we asked too often."""
    if resp.status_code not in (403, 429):
        return None
    after = resp.headers.get("retry-after", "")
    if after.isascii() and after.isdigit():
        return float(after)
    reset = resp.headers.get("x-ratelimit-reset", "")
    if resp.headers.get("x-ratelimit-remaining") == "0" and reset.isascii() and reset.isdigit():
        return max(float(reset) - time.time(), 0.0) + 1.0
    if resp.status_code == 429 or "rate limit" in resp.text[:2000].lower():
        return LIMIT_PAUSE_S
    return None


class Rest:
    """Requests to one repository's API, without any of its own: the adapters say what is asked."""

    kind = "github"

    def __init__(self, token: str, repo: str, api_url: str = API, members_token: str = "") -> None:
        """`members_token` only reads team members, which the Actions token may not."""
        if not token:
            raise ScmError("GITHUB_TOKEN is not set in this process's environment")
        for name, value in (("GITHUB_TOKEN", token), ("EG_MEMBERS_TOKEN", members_token)):
            if value and not TOKEN.fullmatch(value):
                raise ScmError(f"{name} has a space or a line break in it; store it again without")
        if not API_URL.fullmatch(api_url):  # the token goes there
            raise ScmError("the GitHub API address must be https, without a user or a query")
        self.repo = repo
        self._members_token = members_token
        self._login: str | None = None  # looked up once, only if needed
        self._seen: dict[tuple, tuple[str, httpx.Response]] = {}  # answers by request, with ETag
        self.usage: dict[str, float] = dict.fromkeys(
            ("requests", "unchanged", "retries", "rate_limited", "waited_s"), 0
        )
        self._client = httpx.Client(
            base_url=api_url,
            timeout=15.0,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "emissiongate-gate",
            },
        )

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
                pause = _limit(resp)
                if pause is not None:  # it was refused, so a write may be sent again as well
                    self.usage["rate_limited"] += 1
                    problem = ScmError(f"{what}: GitHub's rate limit", status, "rate_limited")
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
            raise ScmError(f"{what}: HTTP {resp.status_code}, and it does not say where on GitHub")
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


class GitHub(Rest):
    """What the gate asks and writes. It has no way to write to a repository's contents."""

    @staticmethod
    def _pull(item: dict) -> PullRequest:
        """What decides whether a result may be published has to be there: a gap would read as a
        newer push, or as a pull request that is closed."""
        return PullRequest(
            number=int(item["number"]),
            open=_said(item["state"]) == "open",
            head_sha=_said(item["head"]["sha"]),
            base_ref=_said(item["base"]["ref"]),
            changed_files=item.get("changed_files"),  # absent in a list of pull requests
            author=str((item.get("user") or {}).get("login") or ""),
        )

    # ---- reads ---------------------------------------------------------------------------------

    @_understood
    def labels(self, pr: int) -> list[str]:
        return [x["name"] for x in self._paged(f"/repos/{self.repo}/issues/{pr}/labels")]

    @_understood
    def comments(self, pr: int) -> list[dict]:
        return self._paged(f"/repos/{self.repo}/issues/{pr}/comments")

    @_understood
    def label_event(self, pr: int, label: str) -> dict | None:
        """The latest event that added `label` to the PR."""
        events = self._paged(f"/repos/{self.repo}/issues/{pr}/events")
        added = [
            e
            for e in events
            if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == label
        ]
        return added[-1] if added else None

    @_understood
    def pull(self, pr: int) -> PullRequest:
        return self._pull(self._request("GET", f"/repos/{self.repo}/pulls/{pr}").json())

    @_understood
    def commit_pulls(self, sha: str) -> list[PullRequest]:
        """Pull requests associated with a commit (open PRs whose head it is, among others)."""
        return [self._pull(x) for x in self._paged(f"/repos/{self.repo}/commits/{sha}/pulls")]

    @_understood
    def pull_files(self, pr: int) -> list[ChangedFile]:
        files = self._paged(f"/repos/{self.repo}/pulls/{pr}/files")
        if len(files) >= MAX_FILES:
            raise ScmError(
                f"#{pr} changes {MAX_FILES} files or more, and GitHub lists no more",
                code="incomplete",
            )
        return [
            ChangedFile(str(f["filename"]), f.get("previous_filename"), f.get("patch"))
            for f in files
        ]

    @_understood
    def reviews(self, pr: int) -> list[dict]:
        return self._paged(f"/repos/{self.repo}/pulls/{pr}/reviews")

    @_understood
    def permission(self, login: str) -> str:
        """The user's role on the repository; "none" if they are not a collaborator."""
        try:
            data = self._request(
                "GET", f"/repos/{self.repo}/collaborators/{login}/permission"
            ).json()
        except ScmError as exc:
            if exc.status == 404:
                return "none"
            raise
        return str(data.get("role_name") or data.get("permission") or "none")

    @_understood
    def member(self, team: str, login: str) -> bool:
        """Active members only, not people who were invited. GitHub answers 404 for someone who is
        not in the team, and also for a team that the token may not see."""
        org = self.repo.split("/")[0]
        headers = (
            {"Authorization": f"Bearer {self._members_token}"} if self._members_token else None
        )
        try:
            data = self._request(
                "GET", f"/orgs/{org}/teams/{team}/memberships/{login}", headers=headers
            ).json()
        except ScmError as exc:
            if exc.status == 404:
                return False
            raise
        return data.get("state") == "active"

    @_understood
    def acceptance(self, pr: int, label: str, head_sha: str) -> tuple[str | None, str | None]:
        """(who accepted, their reason) for exactly `head_sha`, or (None, None).

        Bound to the head commit server-side (THREAT_MODEL B4): the label must be on the PR, the
        latest event that added it must be by a human (`User`), and that same person must have
        submitted a review whose `commit_id` is the head SHA, with the reason as its body, and hold
        write, maintain or admin permission. A new push changes the head SHA, so an acknowledgement
        never carries over, whatever the commit dates say; a bot label or someone else's unrelated
        review never completes one. API errors other than "not a collaborator" propagate, and the
        caller fails closed (invariant 14).
        """
        if label not in self.labels(pr):
            return None, None
        event = self.label_event(pr, label)
        actor = (event or {}).get("actor") or {}
        if actor.get("type") != "User" or not actor.get("login"):
            return None, None
        login = actor["login"]
        theirs = [
            r
            for r in self.reviews(pr)
            if r.get("commit_id") == head_sha
            and r.get("state") in ACK_REVIEW_STATES
            and (r.get("user") or {}).get("type") == "User"
            and (r.get("user") or {}).get("login") == login
            and (r.get("body") or "").strip()
        ]
        if not theirs or self.permission(login) not in ACK_PERMISSIONS:
            return None, None
        return login, theirs[-1]["body"].strip()  # the API lists reviews oldest first

    # ---- the only writes -----------------------------------------------------------------------

    def _own_login(self) -> str:
        """The account this token writes as. The Actions token may not read /user (HTTP 403), and
        writes as `github-actions[bot]`. Any other failure propagates: guessing would post a second
        comment, or pick someone else's."""
        if self._login is None:
            try:
                self._login = str(self._request("GET", "/user").json()["login"])
            except ScmError as exc:
                if exc.status != 403 or exc.code != "refused":
                    raise
                self._login = ACTIONS_LOGIN
        return self._login

    @_understood
    def upsert_comment(self, pr: int, body: str) -> str:
        """Update the gate's own sticky comment, or post it.

        Anyone can post the marker, and whoever wrote a comment can edit it later, so a comment by
        any other account, person or bot, is never reused (THREAT_MODEL B5.11)."""
        if not body.startswith(MARKER):
            raise ScmError("gate comment must start with the sticky marker")
        for last in (False, True):
            for c in self.comments(pr):
                author = (c.get("user") or {}).get("login")
                if (c.get("body") or "").startswith(MARKER) and author == self._own_login():
                    path = f"/repos/{self.repo}/issues/comments/{int(c['id'])}"
                    resp = self._request("PATCH", path, json={"body": body})
                    return str(resp.json()["html_url"])
            path = f"/repos/{self.repo}/issues/{pr}/comments"
            try:
                resp = self._request("POST", path, json={"body": body})
                return str(resp.json()["html_url"])
            except Unsure:
                if last:
                    raise
                self._wait(PAUSE_S, "the comment", None, "unavailable")
        raise AssertionError  # the loop returns or raises

    @_understood
    def set_check(
        self,
        head_sha: str,
        name: str,
        conclusion: str,
        title: str,
        summary: str,
        annotations: Sequence[Annotation] = (),
        run_id: str = "",
    ) -> str:
        """A completed check run on `head_sha` (needs `checks: write`)."""
        if conclusion not in CHECK_CONCLUSIONS:
            raise ScmError(f"unsupported check conclusion {conclusion!r}")
        output: dict = {"title": title[:200], "summary": summary[:60000]}
        if annotations:
            output["annotations"] = [
                {
                    "path": a.path,
                    "start_line": a.line,
                    "end_line": a.line,
                    "annotation_level": a.level,
                    "title": a.title[:255],
                    "message": a.message[:2000],
                }
                for a in annotations[:MAX_ANNOTATIONS]
            ]
        doc = {
            "name": name,
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": output,
        } | ({"external_id": run_id} if run_id else {})
        for last in (False, True):
            try:
                resp = self._request("POST", f"/repos/{self.repo}/check-runs", json=doc)
                return str(resp.json()["html_url"])
            except Unsure:
                if last or not run_id:
                    raise
                self._wait(PAUSE_S, "the check", None, "unavailable")
            if (url := self._check_of(head_sha, name, run_id)) is not None:
                return url
        raise AssertionError  # the loop returns or raises

    def _check_of(self, head_sha: str, name: str, run_id: str) -> str | None:
        """The check that this run has already set, if it has."""
        found = self._request(
            "GET",
            f"/repos/{self.repo}/commits/{head_sha}/check-runs",
            params={"check_name": name, "per_page": 100},
        ).json()["check_runs"]
        return next((str(c["html_url"]) for c in found if c.get("external_id") == run_id), None)
