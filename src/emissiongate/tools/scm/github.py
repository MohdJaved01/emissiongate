"""GitHub REST via httpx (ADR-0011), on github.com or GitHub Enterprise.

The gate reads the pull request, labels, reviews, permissions and comments; it writes one sticky
comment and one check run per head commit. It never pushes, approves or merges (AGENTS.md
invariant 14).

The token comes from the environment of the process (GitHub Actions' ephemeral GITHUB_TOKEN, or a
human's terminal). It is never written to a file, log, report or ledger (invariant 13).
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence

import httpx

from emissiongate.tools.scm import (
    CHECK_CONCLUSIONS,
    MARKER,
    MAX_ANNOTATIONS,
    Annotation,
    ChangedFile,
    PullRequest,
    ScmError,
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


class GitHub:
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

    def _request(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        last: ScmError | None = None
        for attempt in range(3):  # 1 try + 2 retries (GATE §5)
            try:
                resp = self._client.request(method, path, **kwargs)  # type: ignore[arg-type]
                if resp.status_code >= 500:
                    raise ScmError(f"{method} {path}: HTTP {resp.status_code}", resp.status_code)
                if resp.status_code >= 400:
                    raise ScmError(
                        f"{method} {path}: HTTP {resp.status_code} {resp.text[:200]}",
                        resp.status_code,
                    )
                return resp
            except httpx.HTTPError as exc:  # its text can quote a header, and so a token
                last = ScmError(f"{method} {path}: {type(exc).__name__}")
                time.sleep(1.5 * (attempt + 1))
            except ScmError as exc:
                last = exc
                if (exc.status or 0) < 500:
                    break
                time.sleep(1.5 * (attempt + 1))
        raise ScmError(str(last), getattr(last, "status", None))

    def _paged(self, path: str) -> list[dict]:
        """Every item of a list. An answer cut short could hide the one that matters."""
        out: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            resp = self._request("GET", path, params={"per_page": 100, "page": page})
            items = resp.json()
            out.extend(items)
            if len(items) < 100 and "next" not in resp.links:
                return out
        raise ScmError(f"GET {path}: more than {MAX_PAGES} pages")

    @staticmethod
    def _pull(item: dict) -> PullRequest:
        return PullRequest(
            number=int(item["number"]),
            open=item.get("state") == "open",
            head_sha=str((item.get("head") or {}).get("sha") or ""),
            base_ref=str((item.get("base") or {}).get("ref") or ""),
            changed_files=item.get("changed_files"),  # absent in a list of pull requests
            author=str((item.get("user") or {}).get("login") or ""),
        )

    # ---- reads ---------------------------------------------------------------------------------

    def labels(self, pr: int) -> list[str]:
        return [x["name"] for x in self._paged(f"/repos/{self.repo}/issues/{pr}/labels")]

    def comments(self, pr: int) -> list[dict]:
        return self._paged(f"/repos/{self.repo}/issues/{pr}/comments")

    def label_event(self, pr: int, label: str) -> dict | None:
        """The latest event that added `label` to the PR."""
        events = self._paged(f"/repos/{self.repo}/issues/{pr}/events")
        added = [
            e
            for e in events
            if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == label
        ]
        return added[-1] if added else None

    def pull(self, pr: int) -> PullRequest:
        return self._pull(self._request("GET", f"/repos/{self.repo}/pulls/{pr}").json())

    def commit_pulls(self, sha: str) -> list[PullRequest]:
        """Pull requests associated with a commit (open PRs whose head it is, among others)."""
        return [self._pull(x) for x in self._paged(f"/repos/{self.repo}/commits/{sha}/pulls")]

    def pull_files(self, pr: int) -> list[ChangedFile]:
        files = self._paged(f"/repos/{self.repo}/pulls/{pr}/files")
        if len(files) >= MAX_FILES:
            raise ScmError(f"#{pr} changes {MAX_FILES} files or more, and GitHub lists no more")
        return [
            ChangedFile(str(f["filename"]), f.get("previous_filename"), f.get("patch"))
            for f in files
        ]

    def reviews(self, pr: int) -> list[dict]:
        return self._paged(f"/repos/{self.repo}/pulls/{pr}/reviews")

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
                if exc.status != 403:
                    raise
                self._login = ACTIONS_LOGIN
        return self._login

    def upsert_comment(self, pr: int, body: str) -> str:
        """Update the gate's own sticky comment, or post it.

        Anyone can post the marker, and whoever wrote a comment can edit it later, so a comment by
        any other account, person or bot, is never reused (THREAT_MODEL B5.11)."""
        if not body.startswith(MARKER):
            raise ScmError("gate comment must start with the sticky marker")
        for c in self.comments(pr):
            author = (c.get("user") or {}).get("login")
            if (c.get("body") or "").startswith(MARKER) and author == self._own_login():
                resp = self._request(
                    "PATCH", f"/repos/{self.repo}/issues/comments/{c['id']}", json={"body": body}
                )
                return str(resp.json()["html_url"])
        path = f"/repos/{self.repo}/issues/{pr}/comments"
        resp = self._request("POST", path, json={"body": body})
        return str(resp.json()["html_url"])

    def set_check(
        self,
        head_sha: str,
        name: str,
        conclusion: str,
        title: str,
        summary: str,
        annotations: Sequence[Annotation] = (),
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
        resp = self._request(
            "POST",
            f"/repos/{self.repo}/check-runs",
            json={
                "name": name,
                "head_sha": head_sha,
                "status": "completed",
                "conclusion": conclusion,
                "output": output,
            },
        )
        return str(resp.json()["html_url"])
