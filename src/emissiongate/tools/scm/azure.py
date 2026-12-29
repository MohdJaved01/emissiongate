"""Azure Repos, in Azure DevOps or on a server of one's own (ADR-0073).

The token is the one of the pipeline's job (`System.AccessToken`), which ends with it. The build
service needs the right "Contribute to pull requests" for the repository and nothing more. It never
votes or completes a pull request (AGENTS.md invariant 14).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from emissiongate.tools.scm import PullRequest, ScmError
from emissiongate.tools.scm.named import ByComment, Comment, account
from emissiongate.tools.scm.rest import LIMIT_PAUSE_S, said, seconds, understood

VERSION = {"api-version": "7.1"}
HEADS = "refs/heads/"


class Azure(ByComment):
    kind = "azure"
    platform = "Azure DevOps"
    # https://dev.azure.com/ORGANISATION, or a server's https://HOST/COLLECTION.
    address = re.compile(
        r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?"
        r"(?:/[A-Za-z0-9][A-Za-z0-9._-]*){1,3}/?"
    )

    def __init__(self, token: str, repo: str, organisation: str) -> None:
        super().__init__(
            {"SYSTEM_ACCESSTOKEN": token}, repo, organisation, {"Authorization": f"Bearer {token}"}
        )
        project, _, name = repo.partition("/")
        if not project or not name or "/" in name:
            raise ScmError("on Azure DevOps the repository is given as project/repository")
        self._git = f"/{quote(project)}/_apis/git/repositories/{quote(name)}"
        self._page = f"{organisation.rstrip('/')}/{quote(project)}/_git/{quote(name)}/pullrequest"

    def _more(self) -> dict[str, Any]:
        return {"params": VERSION}

    def _limit(self, resp: httpx.Response) -> float | None:
        if resp.status_code != 429:
            return None
        wait = seconds(resp.headers.get("retry-after", ""))
        return LIMIT_PAUSE_S if wait is None else wait

    @understood
    def pull(self, pr: int) -> PullRequest:
        item = self._request("GET", f"{self._git}/pullRequests/{pr}", params=VERSION).json()
        target = said(item["targetRefName"])
        if not target.startswith(HEADS):
            raise ValueError
        return PullRequest(
            number=int(item["pullRequestId"]),
            open=said(item["status"]) == "active",
            head_sha=said(item["lastMergeSourceCommit"]["commitId"]),
            base_ref=target.removeprefix(HEADS),
            author=account(item["createdBy"]["id"]),
        )

    @understood
    def tip(self, branch: str) -> str:
        params = VERSION | {"filter": f"heads/{branch}"}  # all that begin so
        found = self._request("GET", f"{self._git}/refs", params=params).json()["value"]
        (one,) = [r for r in found if r["name"] == f"{HEADS}{branch}"]
        return said(one["objectId"])

    def _comments(self, pr: int) -> list[Comment]:
        path = f"{self._git}/pullRequests/{pr}/threads"
        found = []
        for thread in self._request("GET", path, params=VERSION).json()["value"]:
            for c in thread["comments"]:
                if thread.get("isDeleted") or c.get("isDeleted") or c["commentType"] != "text":
                    continue
                written, changed = said(c["publishedDate"]), said(c["lastContentUpdatedDate"])
                place = f"{path}/{int(thread['id'])}/comments/{int(c['id'])}"
                item = Comment(
                    place,
                    account(c["author"]["id"]),
                    str(c.get("content") or ""),
                    changed != written,
                )
                found.append((written, int(thread["id"]), int(c["id"]), item))
        return [item for *_, item in sorted(found, key=lambda f: f[:3])]

    def _write(self, pr: int, body: str) -> tuple[Comment, str]:
        path = f"{self._git}/pullRequests/{pr}/threads"
        # No status: an open thread would have to be resolved before the pull request can complete.
        sent = {"comments": [{"parentCommentId": 0, "content": body, "commentType": "text"}]}
        thread = self._request("POST", path, params=VERSION, json=sent).json()
        (first,) = thread["comments"]
        place = f"{path}/{int(thread['id'])}/comments/{int(first['id'])}"
        url = f"{self._page}/{pr}?discussionId={int(thread['id'])}"
        return Comment(place, account(first["author"]["id"]), body, False), url
