"""GitHub for the sweep's delivery (ADR-0068): branches of its own, and pull requests from them.

It never pushes to a branch that is there for something else, never forces, merges, approves or
closes. A file is written only where the content it replaces is still the one that was read: GitHub
refuses it otherwise.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator, Sequence
from datetime import datetime
from urllib.parse import quote

import httpx

from emissiongate.core.delivery import PREFIX, Opened, Outcome
from emissiongate.tools.scm import Approval, Kept, PullRequest, ScmError
from emissiongate.tools.scm.github import GitHubRest
from emissiongate.tools.scm.rest import MAX_PAGES, PAUSE_S, Unsure, said, understood

MAX_ARCHIVE = 64 * 1024 * 1024
MAX_COMPARED = 300  # GitHub lists no more files of a comparison, and does not say so
BRANCH = re.compile(rf"{PREFIX}[a-z0-9][a-z0-9-]{{0,120}}")


def _time(value: object) -> datetime:
    return datetime.fromisoformat(said(value))


class GitHubFixes(GitHubRest):
    # ---- reads ---------------------------------------------------------------------------------

    @understood
    def default_branch(self) -> str:
        return said(self._request("GET", f"/repos/{self.repo}").json()["default_branch"])

    @understood
    def head(self, branch: str) -> str | None:
        try:
            found = self._request("GET", f"/repos/{self.repo}/git/ref/heads/{quote(branch)}").json()
        except ScmError as exc:
            if exc.status == 404:
                return None
            raise
        return said(found["object"]["sha"])

    def _opened(self, item: dict) -> Opened | None:
        """One of ours, or None. A fork can have a branch of the same name: that is not ours."""
        head = item["head"]
        if ((head.get("repo") or {}).get("full_name") or "").lower() != self.repo.lower():
            return None
        merged, closed = item.get("merged_at"), item.get("closed_at")
        outcome: Outcome = "open"
        if said(item["state"]) != "open":
            outcome = "merged" if merged else "closed"
        return Opened(
            number=int(item["number"]),
            branch=said(head["ref"]),
            outcome=outcome,
            created_at=_time(item["created_at"]),
            labels=tuple(sorted(str(x["name"]) for x in item["labels"])),
            closed_at=_time(closed) if closed else None,
            head_sha=said(head["sha"]),
            body=str(item.get("body") or ""),
            url=said(item["html_url"]),
        )

    def _pulls(self, **params: str) -> Iterator[dict]:
        """Page by page, so that who reads can stop."""
        path = f"/repos/{self.repo}/pulls"
        for page in range(1, MAX_PAGES + 1):
            asked = params | {"per_page": "100", "page": str(page)}
            items = self._request("GET", path, params=asked).json()
            if not isinstance(items, list):
                raise TypeError
            yield from items
            if len(items) < 100:
                return
        raise ScmError(f"GET {path}: more than {MAX_PAGES} pages", code="incomplete")

    @understood
    def pulls_of(self, branch: str) -> list[Opened]:
        owner = self.repo.split("/")[0]
        found = map(self._opened, self._pulls(state="all", head=f"{owner}:{branch}"))
        return [o for o in found if o is not None and o.branch == branch]

    @understood
    def ours(self, since: datetime) -> list[Opened]:
        found: dict[int, Opened] = {}
        for x in self._pulls(state="open"):
            o = self._opened(x)
            if o is not None and o.branch.startswith(PREFIX):
                found[o.number] = o
        for x in self._pulls(state="closed", sort="updated", direction="desc"):
            if _time(x["updated_at"]) < since:  # nothing after it was opened or closed since
                break
            o = self._opened(x)
            if o is None or not o.branch.startswith(PREFIX):
                continue
            if max(o.created_at, o.closed_at or o.created_at) >= since:
                found[o.number] = o
        return [found[n] for n in sorted(found)]

    @understood
    def difference(self, base: str, branch: str) -> dict[str, str | None]:
        path = f"/repos/{self.repo}/compare/{quote(base, safe='')}...{quote(branch, safe='')}"
        files = self._request("GET", path).json()["files"]
        if len(files) >= MAX_COMPARED:
            raise ScmError(f"{branch} differs in {MAX_COMPARED} files or more", code="incomplete")
        out: dict[str, str | None] = {}
        for f in files:
            out[said(f["filename"])] = None if f["status"] == "removed" else said(f["sha"])
            if f.get("previous_filename"):
                out[said(f["previous_filename"])] = None
        return out

    @understood
    def blob(self, branch: str, path: str) -> str | None:
        where = f"/repos/{self.repo}/contents/{quote(path)}"
        try:
            found = self._request("GET", where, params={"ref": f"refs/heads/{branch}"}).json()
        except ScmError as exc:
            if exc.status == 404:
                return None
            raise
        return said(found["sha"])

    @understood
    def approvals(self, run: str) -> list[Approval]:
        path = f"/repos/{self.repo}/actions/runs/{int(run)}/approvals"
        return [
            Approval(said(x["user"]["login"]), tuple(said(e["name"]) for e in x["environments"]))
            for x in self._request("GET", path).json()
            if x["state"] == "approved" and x["user"]["type"] == "User"
        ]

    @understood
    def closed_by(self, pr: int) -> str:
        found = self._request("GET", f"/repos/{self.repo}/issues/{pr}").json()
        return str((found.get("closed_by") or {}).get("login") or "")

    @understood
    def merged(self, since: datetime) -> list[PullRequest]:
        """By the time of the last change, which is not before the merge."""
        path, out = f"/repos/{self.repo}/pulls", []
        for page in range(1, MAX_PAGES + 1):
            asked = {"state": "closed", "sort": "updated", "direction": "desc"}
            asked |= {"per_page": "100", "page": str(page)}
            items = self._request("GET", path, params=asked).json()
            for x in items:
                if x.get("merged_at") and _time(x["merged_at"]) >= since:
                    head, base = said(x["head"]["sha"]), said(x["base"]["ref"])
                    out.append(PullRequest(int(x["number"]), False, head, base))
            if len(items) < 100 or _time(items[-1]["updated_at"]) < since:
                return sorted(out, key=lambda p: p.number)
        raise ScmError(f"GET {path}: more than {MAX_PAGES} pages", code="incomplete")

    @understood
    def artefacts(self, name: str) -> list[Kept]:
        path, asked = f"/repos/{self.repo}/actions/artifacts", {"name": name, "per_page": "100"}
        found = self._request("GET", path, params=asked).json()["artifacts"]
        kept = [
            Kept(
                int(x["id"]),
                x["expired"] is True,
                int(x["workflow_run"]["id"]),
                said(x["workflow_run"]["head_sha"]),
            )
            for x in found
            if x["name"] == name and x.get("workflow_run")
        ]
        return sorted(kept, key=lambda k: -k.id)

    @understood
    def origin_of(self, run: int) -> tuple[str, str]:
        found = self._request("GET", f"/repos/{self.repo}/actions/runs/{run}").json()
        return said(found["event"]), said(found["path"]).partition("@")[0]

    def download(self, artefact: int) -> bytes:
        """GitHub answers with an address at its storage. The token does not go there."""
        what = f"artefact {artefact}"
        self.usage["requests"] += 1
        try:
            path = f"/repos/{self.repo}/actions/artifacts/{artefact}/zip"
            moved = self._client.get(path)
            where = httpx.URL(moved.headers.get("location", ""))
            if moved.status_code != 302 or where.scheme != "https" or not where.host:
                raise ScmError(f"{what}: HTTP {moved.status_code}", moved.status_code)
            data = bytearray()
            with httpx.stream("GET", where, timeout=30.0, follow_redirects=False) as resp:
                if resp.status_code != 200:
                    raise ScmError(f"{what}: HTTP {resp.status_code}", resp.status_code)
                for part in resp.iter_bytes():
                    data += part
                    if len(data) > MAX_ARCHIVE:
                        raise ScmError(f"{what} is too large")
            return bytes(data)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ScmError(f"{what}: {type(exc).__name__}", None, "unavailable") from None

    # ---- the only writes -----------------------------------------------------------------------

    @staticmethod
    def _own(branch: str) -> None:
        if not BRANCH.fullmatch(branch):
            raise ScmError(f"{branch[:100]!r} is not a branch of ours")

    @understood
    def create_branch(self, name: str, sha: str) -> None:
        self._own(name)
        doc = {"ref": f"refs/heads/{name}", "sha": sha}
        try:
            self._request("POST", f"/repos/{self.repo}/git/refs", json=doc)
        except Unsure:
            if self.head(name) != sha:
                raise

    @understood
    def commit(self, branch: str, path: str, content: bytes, replaces: str, message: str) -> str:
        self._own(branch)
        doc = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": branch,
        } | ({"sha": replaces} if replaces else {})
        where = f"/repos/{self.repo}/contents/{quote(path)}"
        return said(self._request("PUT", where, json=doc).json()["commit"]["sha"])

    @understood
    def open(self, branch: str, base: str, title: str, body: str) -> tuple[int, str]:
        self._own(branch)
        doc = {"title": title, "head": branch, "base": base, "body": body}
        for last in (False, True):
            try:
                made = self._request("POST", f"/repos/{self.repo}/pulls", json=doc).json()
                return int(made["number"]), said(made["html_url"])
            except Unsure:
                if last:
                    raise
                self._wait(PAUSE_S, "the pull request", None, "unavailable")
            for o in self.pulls_of(branch):  # it may have been opened, and the answer lost
                if o.outcome == "open":
                    return o.number, o.url
        raise AssertionError  # the loop returns or raises

    @understood
    def label(self, pr: int, labels: Sequence[str]) -> None:
        path = f"/repos/{self.repo}/issues/{pr}/labels"
        self._request("POST", path, json={"labels": list(labels)})
