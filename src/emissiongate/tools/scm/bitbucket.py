"""Bitbucket Cloud (ADR-0073). Not Data Center, whose API is another one.

The token is a repository access token with the right to write pull requests, from the step's
environment. This never approves or merges (AGENTS.md invariant 14).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx

from emissiongate.tools.scm import MARKER, PullRequest, ScmError
from emissiongate.tools.scm.named import ByComment, Comment, account
from emissiongate.tools.scm.rest import LIMIT_PAUSE_S, MAX_PAGES, said, seconds, understood

API = "https://api.bitbucket.org/2.0"
# Bitbucket shows HTML as text. This is a link that is defined and never used, so it shows nothing.
HIDDEN = "[//]: # (emissiongate-gate)"
HTML = re.compile(r"<details><summary>.*?</summary>|</?(?:details|sub|span)>")
SAME_TIME = timedelta(seconds=1)  # its two times of one new comment differ a little


class Bitbucket(ByComment):
    kind = "bitbucket"
    platform = "Bitbucket"
    address = re.compile(re.escape(API))
    marker = HIDDEN

    def __init__(self, token: str, repo: str) -> None:
        super().__init__(
            {"BITBUCKET_TOKEN": token}, repo, API, {"Authorization": f"Bearer {token}"}
        )
        workspace, _, name = repo.partition("/")
        if not workspace or not name or "/" in name:
            raise ScmError("on Bitbucket the repository is given as workspace/repository")
        self._repo = f"/repositories/{quote(workspace)}/{quote(name)}"

    def _limit(self, resp: httpx.Response) -> float | None:
        if resp.status_code != 429:
            return None
        wait = seconds(resp.headers.get("retry-after", ""))
        return LIMIT_PAUSE_S if wait is None else wait

    @understood
    def pull(self, pr: int) -> PullRequest:
        item = self._request("GET", f"{self._repo}/pullrequests/{pr}").json()
        short = said(item["source"]["commit"]["hash"])  # it gives only the first characters
        full = said(self._request("GET", f"{self._repo}/commit/{quote(short)}").json()["hash"])
        if not full.startswith(short) or len(short) < 12:
            raise ValueError
        return PullRequest(
            number=int(item["id"]),
            open=said(item["state"]) == "OPEN",
            head_sha=full,
            base_ref=said(item["destination"]["branch"]["name"]),
            author=account(item["author"]["uuid"]) if item.get("author") else "",
        )

    @understood
    def tip(self, branch: str) -> str:
        path = f"{self._repo}/refs/branches/{quote(branch, safe='')}"
        return said(self._request("GET", path).json()["target"]["hash"])

    def _comments(self, pr: int) -> list[Comment]:
        path = f"{self._repo}/pullrequests/{pr}/comments"
        found = []
        for page in range(1, MAX_PAGES + 1):
            answer = self._request("GET", path, params={"pagelen": 100, "page": page}).json()
            for c in answer["values"]:
                if c.get("deleted") or not c.get("user"):  # the account is gone
                    continue
                times = [datetime.fromisoformat(said(c[k])) for k in ("created_on", "updated_on")]
                item = Comment(
                    f"{path}/{int(c['id'])}",
                    account(c["user"]["uuid"]),
                    str(c["content"]["raw"] or ""),
                    abs(times[1] - times[0]) > SAME_TIME,
                )
                found.append((int(c["id"]), item))
            if not answer.get("next"):
                return [item for _, item in sorted(found, key=lambda f: f[0])]
        raise ScmError(f"GET {path}: more than {MAX_PAGES} pages")

    def _shown(self, body: str) -> str:
        return HTML.sub("", body.replace(MARKER, HIDDEN + "\n", 1))

    def _write(self, pr: int, body: str) -> tuple[Comment, str]:
        path = f"{self._repo}/pullrequests/{pr}/comments"
        c = self._request("POST", path, json={"content": {"raw": body}}).json()
        url = f"https://bitbucket.org/{self.repo}/pull-requests/{pr}#comment-{int(c['id'])}"
        return Comment(f"{path}/{int(c['id'])}", account(c["user"]["uuid"]), body, False), url
