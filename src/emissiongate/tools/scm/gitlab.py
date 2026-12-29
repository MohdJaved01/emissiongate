"""GitLab's REST API, on gitlab.com or a server of one's own (ADR-0072).

Here the gate's own job is the check: a commit status could be set by anyone who may push. So this
reads the merge request, its labels, comments and members, and writes one comment. It never
approves or merges (AGENTS.md invariant 14).

The token is a project or group access token with the scope `api`, from the job's environment. It is
never written to a file, log, report or ledger (invariant 13).
"""

from __future__ import annotations

import re
from urllib.parse import quote

import httpx

from emissiongate.tools.scm import MARKER, Fits, PullRequest, ScmError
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

DEVELOPER = 30  # may push, as "write" on GitHub
# What accepts: the commit in full, then the reason. Another commit that begins with the same 8
# characters is made within minutes, and would inherit the acceptance.
NAMED = re.compile(r"\s*`?([0-9a-f]{40,64})`?(?=[\s:,])[\s:,-]*(\S.*)", re.S)
# A line that begins so is a command, and runs with the rights of whoever wrote the comment.
COMMAND = re.compile(r"(?m)^([^\S\n]*)/")


class GitLab(Rest):
    kind = "gitlab"
    platform = "GitLab"
    # A server can be below a path.
    address = re.compile(
        r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?"
        r"(?:/[A-Za-z0-9][A-Za-z0-9_-]*)*/api/v4/?"
    )

    def __init__(self, token: str, repo: str, api_url: str) -> None:
        super().__init__({"GITLAB_TOKEN": token}, repo, api_url, {"PRIVATE-TOKEN": token})
        self._project = f"/projects/{quote(repo, safe='')}"
        self._me: int | None = None

    def _limit(self, resp: httpx.Response) -> float | None:
        if resp.status_code != 429:
            return None
        for wait in (
            seconds(resp.headers.get("retry-after", "")),
            until(resp.headers.get("ratelimit-reset", "")),
        ):
            if wait is not None:
                return wait
        return LIMIT_PAUSE_S

    def _merge_request(self, pr: int) -> dict:
        return self._request("GET", f"{self._project}/merge_requests/{pr}").json()

    @staticmethod
    def _pull(item: dict) -> PullRequest:
        return PullRequest(
            number=int(item["iid"]),
            open=said(item["state"]) == "opened",
            head_sha=said(item["sha"]),
            base_ref=said(item["target_branch"]),
            author=str((item.get("author") or {}).get("username") or ""),
        )

    @understood
    def pull(self, pr: int) -> PullRequest:
        return self._pull(self._merge_request(pr))

    @understood
    def tip(self, branch: str) -> str:
        path = f"{self._project}/repository/branches/{quote(branch, safe='')}"
        return said(self._request("GET", path).json()["commit"]["id"])

    def _comments(self, pr: int) -> list[dict]:
        """The people's, without GitLab's own notes of what happened."""
        notes = self._paged(f"{self._project}/merge_requests/{pr}/notes")
        return [n for n in notes if not n["system"]]

    # ---- who accepted --------------------------------------------------------------------------

    @understood
    def acceptance(
        self, pr: int, label: str, head_sha: str, fits: Fits | None = None
    ) -> tuple[str | None, str | None]:
        """(who accepted, their reason) for exactly `head_sha`, or (None, None).

        As on GitHub (THREAT_MODEL B4): the label must be on the merge request, whoever added it
        last must be a person who may push, and the same person must have given the reason for this
        commit. A comment on GitLab belongs to no commit, so it has to name it in
        full, before the reason. After a push the name is wrong, whatever the dates say. One that
        was changed later does not count: a maintainer may change what somebody else wrote.
        """
        item = self._merge_request(pr)
        if label not in item["labels"] or self._pull(item).head_sha != head_sha:
            return None, None
        events = self._paged(f"{self._project}/merge_requests/{pr}/resource_label_events")
        added = [
            e
            for e in events
            if e["action"] == "add" and (e.get("label") or {}).get("name") == label
        ]
        if not added:
            return None, None
        who = max(added, key=lambda e: int(e["id"])).get("user") or {}
        if not who.get("id"):  # the account is gone
            return None, None
        user, login = int(who["id"]), said(who["username"])
        reasons = [
            (int(n["id"]), found[2].strip())
            for n in self._comments(pr)
            if (n.get("author") or {}).get("id") == user
            and said(n["updated_at"]) == said(n["created_at"])
            and not (n.get("internal") or n.get("confidential"))  # ours would make it public
            and (found := NAMED.fullmatch(n["body"]))
            and head_sha == found[1]
        ]
        if not reasons or not self._person(user) or not self._may_push(user):
            return None, None
        return login, max(reasons)[1]

    def _person(self, user: int) -> bool:
        """Not the account of an access token or a service."""
        bot = self._request("GET", f"/users/{user}").json()["bot"]
        if not isinstance(bot, bool):
            raise TypeError
        return not bot

    def _may_push(self, user: int) -> bool:
        found = self._found(f"{self._project}/members/all/{user}")
        return bool(
            found and found["state"] == "active" and int(found["access_level"]) >= DEVELOPER
        )

    def _found(self, path: str) -> dict | None:
        try:
            return self._request("GET", path).json()
        except ScmError as exc:
            if exc.status == 404:
                return None
            raise

    @understood
    def member(self, team: str, login: str) -> bool:
        """`team` is a group directly below the project's top one, and its own members count, not
        those of the groups above it. GitLab answers 404 for somebody who is not in it, and also
        for a group that the token may not see."""
        same = [
            u
            for u in self._request("GET", "/users", params={"username": login}).json()
            if said(u["username"]).casefold() == login.casefold()
        ]
        if len(same) != 1:
            return False
        group = quote(f"{self.repo.split('/')[0]}/{team}", safe="")
        found = self._found(f"/groups/{group}/members/{int(same[0]['id'])}")
        return bool(found and found["state"] == "active")

    # ---- the only write ------------------------------------------------------------------------

    def _own(self) -> int:
        if self._me is None:
            self._me = int(self._request("GET", "/user").json()["id"])
        return self._me

    @understood
    def upsert_comment(self, pr: int, body: str) -> str:
        """Update the gate's own comment, or post it. One by another account is never reused: its
        author could change it later (THREAT_MODEL B5.11)."""
        if not body.startswith(MARKER):
            raise ScmError("gate comment must start with the sticky marker")
        sent = {"body": COMMAND.sub(r"\1&#47;", body)}
        url = said(self._merge_request(pr)["web_url"])
        notes = f"{self._project}/merge_requests/{pr}/notes"
        for last in (False, True):
            mine = [
                int(n["id"])
                for n in self._comments(pr)
                if n["body"].startswith(MARKER) and (n.get("author") or {}).get("id") == self._own()
            ]
            try:
                if mine:
                    resp = self._request("PUT", f"{notes}/{min(mine)}", json=sent)
                else:
                    resp = self._request("POST", notes, json=sent)
                return f"{url}#note_{int(resp.json()['id'])}"
            except Unsure:
                if last:
                    raise
                self._wait(PAUSE_S, "the comment", None, "unavailable")
        raise AssertionError  # the loop returns or raises
