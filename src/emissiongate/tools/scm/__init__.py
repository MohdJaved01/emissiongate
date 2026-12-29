"""What EmissionGate needs from the platform that hosts the code (ADR-0032).

`Discussion` is what the gate needs when its own job is the check (ADR-0072, ADR-0073), `Scm` also
what sets a check, and `Fixes` what the sweep's delivery does (ADR-0068). They are apart, so that
the gate has no code to write to a repository's contents.

The gate reads the pull request, its files, labels, reviews and permissions. It writes one sticky
comment and one check per head commit, nothing else (AGENTS.md invariant 14). An adapter that cannot
answer raises `ScmError`, and never returns a part of the answer: the callers fail closed on it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from emissiongate.contracts import Platform
from emissiongate.core.delivery import Opened

MARKER = "<!-- emissiongate-gate -->"  # what the gate's own comment starts with
Fits = Callable[[str, str], bool]  # who, why: whether that is enough
CHECK_CONCLUSIONS = frozenset({"success", "failure", "neutral"})
MAX_ANNOTATIONS = 50


# Why the platform gave no usable answer (docs/OPERATIONS.md).
Why = Literal["rate_limited", "unavailable", "unexpected_answer", "incomplete", "refused"]


class ScmError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, code: Why = "refused") -> None:
        super().__init__(message)
        self.status = status  # HTTP, when there was an answer
        self.code: Why = code


@dataclass(frozen=True)
class PullRequest:
    number: int
    open: bool
    head_sha: str
    base_ref: str
    changed_files: int | None = None  # how many it says it changes
    author: str = ""  # who opened it; "" if the platform does not say


@dataclass(frozen=True)
class ChangedFile:
    path: str
    previous_path: str | None = None
    patch: str | None = None  # unified diff hunks; absent when the platform leaves them out


@dataclass(frozen=True)
class Annotation:
    path: str
    line: int
    level: Literal["notice", "warning"]
    title: str
    message: str  # plain text


class Discussion(Protocol):
    kind: Platform  # names the calls in the ledger
    usage: dict[str, float]  # what the run cost the platform's limits, for the ledger

    def pull(self, pr: int) -> PullRequest: ...

    def tip(self, branch: str) -> str:
        """The commit that a branch of the repository is at."""
        ...

    def acceptance(
        self, pr: int, label: str, head_sha: str, fits: Fits | None = None
    ) -> tuple[str | None, str | None]:
        """(who accepted exactly `head_sha`, their reason), or (None, None). THREAT_MODEL B4.
        `fits` says of who and why whether that is enough, if several people may have accepted."""
        ...

    def member(self, team: str, login: str) -> bool:
        """Whether someone is in a team of the repository's organisation. "No" also when the token
        may not see the team."""
        ...

    def upsert_comment(self, pr: int, body: str) -> str:
        """Update the gate's own comment, or post it; its URL."""
        ...


class Scm(Discussion, Protocol):
    def commit_pulls(self, sha: str) -> list[PullRequest]:
        """Every pull request the commit is in."""
        ...

    def pull_files(self, pr: int) -> list[ChangedFile]:
        """Every file the pull request changes, or `ScmError` if the list could be incomplete."""
        ...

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
        """A completed check on `head_sha`; its URL. With `run_id` it is set once, however often an
        answer gets lost."""
        ...


@dataclass(frozen=True)
class Approval:
    """Somebody let a job of this run start."""

    login: str
    environments: tuple[str, ...]


@dataclass(frozen=True)
class Kept:
    """An artefact of a workflow run."""

    id: int
    expired: bool
    run: int
    head_sha: str  # the commit the run was for


class Fixes(Protocol):
    """What the sweep's delivery reads and writes: branches of its own, and pull requests."""

    kind: str
    usage: dict[str, float]

    def default_branch(self) -> str: ...

    def head(self, branch: str) -> str | None:
        """The commit that a branch is at, or None if there is no such branch."""
        ...

    def pulls_of(self, branch: str) -> list[Opened]:
        """Every pull request from this branch of the repository, open or not."""
        ...

    def ours(self, since: datetime) -> list[Opened]:
        """Those of the sweep that are open, or were opened or closed after `since`."""
        ...

    def difference(self, base: str, branch: str) -> dict[str, str | None]:
        """Path -> git's name of its content, for what a branch has changed since it left `base`.
        None: it was removed."""
        ...

    def blob(self, branch: str, path: str) -> str | None:
        """Git's name of a file's content on a branch, or None if there is no such file."""
        ...

    def approvals(self, run: str) -> list[Approval]:
        """Who approved the environments of a workflow run."""
        ...

    def closed_by(self, pr: int) -> str: ...

    def merged(self, since: datetime) -> list[PullRequest]:
        """Every pull request that was merged after `since`."""
        ...

    def artefacts(self, name: str) -> list[Kept]:
        """Those with exactly this name, the newest first."""
        ...

    def origin_of(self, run: int) -> tuple[str, str]:
        """(what started a workflow run, its workflow's file). With `workflow_run` that is the
        default branch's."""
        ...

    def download(self, artefact: int) -> bytes:
        """The archive, or `ScmError` if it is too large."""
        ...

    def create_branch(self, name: str, sha: str) -> None: ...

    def commit(self, branch: str, path: str, content: bytes, replaces: str, message: str) -> str:
        """One file in one commit, only if the branch still has `replaces` there; the commit.
        `replaces` "": the file must not exist."""
        ...

    def open(self, branch: str, base: str, title: str, body: str) -> tuple[int, str]:
        """(number, URL)."""
        ...

    def label(self, pr: int, labels: Sequence[str]) -> None: ...


def connect_fixes(repo: str) -> Fixes:
    """As `connect`, for a token that may write contents and pull requests."""
    from emissiongate.tools.scm.fixes import GitHubFixes
    from emissiongate.tools.scm.github import API

    return GitHubFixes(
        os.environ.get("GITHUB_TOKEN", ""), repo, os.environ.get("GITHUB_API_URL") or API
    )


def connect(repo: str) -> Scm:
    """The platform this job runs on. The token and the API's address come from the job's own
    environment: the runner sets `GITHUB_API_URL`. A `.env` file sets neither (`config._load`), so
    no file in a checkout can redirect the token."""
    from emissiongate.tools.scm.github import API, GitHub

    return GitHub(
        os.environ.get("GITHUB_TOKEN", ""),
        repo,
        os.environ.get("GITHUB_API_URL") or API,
        os.environ.get("EG_MEMBERS_TOKEN", ""),
        os.environ.get("EG_GITHUB_APP_ID", ""),
    )


def connect_gitlab(repo: str, api_url: str) -> Discussion:
    """The API's address is the caller's to know: a variable of the pipeline could be set by whoever
    starts it."""
    from emissiongate.tools.scm.gitlab import GitLab

    return GitLab(os.environ.get("GITLAB_TOKEN", ""), repo, api_url)


def connect_azure(repo: str, organisation: str) -> Discussion:
    """Azure Repos. The token is the job's own, which ends with it."""
    from emissiongate.tools.scm.azure import Azure

    return Azure(os.environ.get("SYSTEM_ACCESSTOKEN", ""), repo, organisation)


def connect_bitbucket(repo: str) -> Discussion:
    from emissiongate.tools.scm.bitbucket import Bitbucket

    return Bitbucket(os.environ.get("BITBUCKET_TOKEN", ""), repo)
