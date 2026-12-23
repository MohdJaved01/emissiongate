"""`gate --local`: what a push would change, before it is pushed (ADR-0034).

Finds what to compare: the commit that would be pushed, and where it left the default branch.
Everything the run reads or writes is outside the repository, in one folder per user.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from emissiongate.tools import gitrefs

INFRASTRUCTURE = (".tf", ".tf.json", ".tofu", ".tofu.json", ".tfvars", ".tfvars.json")


@dataclass(frozen=True)
class Local:
    repo: Path
    branch: str  # what `base` was found from
    base: str
    head: str
    changed: tuple[str, ...]  # infrastructure files that differ between the two
    uncommitted: tuple[str, ...]  # infrastructure files with changes that are in no commit


def folder() -> Path:
    """Where a local run keeps the provider mirror and its results."""
    if sys.platform == "win32":
        parent = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        parent = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(parent) / "emissiongate"


@contextmanager
def alone(home: Path, waiting: Callable[[], None], seconds: float = 900) -> Iterator[None]:
    """One local run at a time: they share OpenTofu's data directory, which says where the modules
    of the last `init` are. SQLite's lock ends with the process, however it ends."""
    with closing(sqlite3.connect(home / "lock.sqlite", timeout=0, isolation_level=None)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            waiting()
            lock.execute(f"PRAGMA busy_timeout = {int(seconds * 1000)}")
            lock.execute("BEGIN EXCLUSIVE")
        yield


def find(start: Path, base: str = "", head: str = "") -> Local:
    """What to compare in the repository `start` is in. pre-commit says which commit is pushed;
    otherwise it is the current one. Raises `GitError` if the default branch is not known."""
    repo = gitrefs.toplevel(start)
    branch = base or gitrefs.default_branch(repo)
    to = gitrefs.rev_parse(repo, head or os.environ.get("PRE_COMMIT_TO_REF") or "HEAD")
    since = gitrefs.merge_base(repo, branch, to)
    files = gitrefs.changed(repo, since, to)
    return Local(
        repo,
        branch,
        since,
        to,
        tuple(f for f in files if f.endswith(INFRASTRUCTURE)),
        tuple(f for f in gitrefs.uncommitted(repo) if f.endswith(INFRASTRUCTURE)),
    )
