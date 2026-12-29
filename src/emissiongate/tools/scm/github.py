"""GitHub REST via httpx (ADR-0011), on github.com or GitHub Enterprise.

The gate reads the pull request, labels, reviews, permissions and comments; it writes one sticky
comment and one check run per head commit. It never pushes, approves or merges (AGENTS.md
invariant 14).

The token comes from the environment of the process (GitHub Actions' ephemeral GITHUB_TOKEN, or a
human's terminal). It is never written to a file, log, report or ledger (invariant 13).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import quote

import httpx

from emissiongate.tools.scm import (
    CHECK_CONCLUSIONS,
    MARKER,
    MAX_ANNOTATIONS,
    Annotation,
    ChangedFile,
    Fits,
    PullRequest,
    ScmError,
)
from emissiongate.tools.scm.rest import (
    LIMIT_PAUSE_S,
    PAUSE_S,
    Rest,
    Unsure,
    said,
    seconds,
    understood,
    until,
)

API = "https://api.github.com"
ACTIONS_LOGIN = "github-actions[bot]"
ACK_PERMISSIONS = frozenset({"admin", "maintain", "write"})
ACK_REVIEW_STATES = frozenset({"APPROVED", "COMMENTED"})
MAX_FILES = 3000  # GitHub lists no more files of a pull request than this, and does not say so


class GitHubRest(Rest):
    """How GitHub takes a token and says that we asked too often."""

    kind = "github"
    platform = "GitHub"
    # github.com, GitHub Enterprise Cloud with data residency (api.NAME.ghe.com), or a server's
    # /api/v3.
    address = re.compile(
        r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?(?:/api/v3)?/?"
    )

    def __init__(
        self, token: str, repo: str, api_url: str = API, members_token: str = "", app_id: str = ""
    ) -> None:
        """`members_token` only reads team members, which the Actions token may not. `app_id` is
        the App whose installation token this is, if it is one."""
        super().__init__(
            {"GITHUB_TOKEN": token, "EG_MEMBERS_TOKEN": members_token},
            repo,
            api_url,
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        self._members_token = members_token
        self._app_id = app_id
        self._login: str | None = None  # looked up once, only if needed

    def _limit(self, resp: httpx.Response) -> float | None:
        if resp.status_code not in (403, 429):
            return None
        if (after := seconds(resp.headers.get("retry-after", ""))) is not None:
            return after
        reset = until(resp.headers.get("x-ratelimit-reset", ""))
        if resp.headers.get("x-ratelimit-remaining") == "0" and reset is not None:
            return reset
        if resp.status_code == 429 or "rate limit" in resp.text[:2000].lower():
            return LIMIT_PAUSE_S
        return None


class GitHub(GitHubRest):
    """What the gate asks and writes. It has no way to write to a repository's contents."""

    @staticmethod
    def _pull(item: dict) -> PullRequest:
        """What decides whether a result may be published has to be there: a gap would read as a
        newer push, or as a pull request that is closed."""
        return PullRequest(
            number=int(item["number"]),
            open=said(item["state"]) == "open",
            head_sha=said(item["head"]["sha"]),
            base_ref=said(item["base"]["ref"]),
            changed_files=item.get("changed_files"),  # absent in a list of pull requests
            author=str((item.get("user") or {}).get("login") or ""),
        )

    # ---- reads ---------------------------------------------------------------------------------

    @understood
    def labels(self, pr: int) -> list[str]:
        return [x["name"] for x in self._paged(f"/repos/{self.repo}/issues/{pr}/labels")]

    @understood
    def comments(self, pr: int) -> list[dict]:
        return self._paged(f"/repos/{self.repo}/issues/{pr}/comments")

    @understood
    def label_event(self, pr: int, label: str) -> dict | None:
        """The latest event that added `label` to the PR."""
        events = self._paged(f"/repos/{self.repo}/issues/{pr}/events")
        added = [
            e
            for e in events
            if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == label
        ]
        return added[-1] if added else None

    @understood
    def pull(self, pr: int) -> PullRequest:
        return self._pull(self._request("GET", f"/repos/{self.repo}/pulls/{pr}").json())

    @understood
    def commit_pulls(self, sha: str) -> list[PullRequest]:
        """Pull requests associated with a commit (open PRs whose head it is, among others)."""
        return [self._pull(x) for x in self._paged(f"/repos/{self.repo}/commits/{sha}/pulls")]

    @understood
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

    @understood
    def reviews(self, pr: int) -> list[dict]:
        return self._paged(f"/repos/{self.repo}/pulls/{pr}/reviews")

    @understood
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

    @understood
    def tip(self, branch: str) -> str:
        path = f"/repos/{self.repo}/branches/{quote(branch, safe='')}"
        return said(self._request("GET", path).json()["commit"]["sha"])

    @understood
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

    @understood
    def acceptance(
        self, pr: int, label: str, head_sha: str, fits: Fits | None = None
    ) -> tuple[str | None, str | None]:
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

    def _mine(self, comment: dict) -> bool:
        """Did the account of this token write it? An App cannot ask for its login, but knows its
        ID. A person who uses the same App is not a bot, and could change the comment later."""
        author = comment.get("user") or {}
        if self._app_id:
            app = (comment.get("performed_via_github_app") or {}).get("id")
            return author.get("type") == "Bot" and str(app) == self._app_id
        return author.get("login") == self._own_login()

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

    @understood
    def upsert_comment(self, pr: int, body: str) -> str:
        """Update the gate's own sticky comment, or post it.

        Anyone can post the marker, and whoever wrote a comment can edit it later, so a comment by
        any other account, person or bot, is never reused (THREAT_MODEL B5.11)."""
        if not body.startswith(MARKER):
            raise ScmError("gate comment must start with the sticky marker")
        for last in (False, True):
            for c in self.comments(pr):
                if (c.get("body") or "").startswith(MARKER) and self._mine(c):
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

    @understood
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
