"""The gate as one job of a pipeline that has already planned: GitLab, Jenkins (ADR-0072).

GitHub can run a second workflow that a pull request cannot change. Where there is no such thing,
the job itself is the check, so it runs nothing from the pull request: it reads a plan. Whether the
job can be trusted depends on who may change the pipeline's definition (docs/PIPELINES.md).

The platform says which commit the pull request is at and where it goes, not the job's variables.
"""

from __future__ import annotations

import dataclasses
import shutil
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from emissiongate.config import Settings
from emissiongate.orchestrator.gate import Gate, GateRun, PlanFiles
from emissiongate.tools import gitrefs
from emissiongate.tools.scm import Discussion


class Stop(ValueError):
    """The job cannot give a result for this pull request."""


def _commits(scm: Discussion, pr: int, checkout: Path) -> tuple[str, str]:
    """(the target's commit, the pull request's), after a look at what is checked out."""
    pull = scm.pull(pr)
    if not pull.open:
        raise Stop(f"#{pr} is not open")
    target = f"refs/remotes/origin/{pull.base_ref}"
    try:
        base = gitrefs.rev_parse(checkout, target)
    except gitrefs.GitError as exc:
        raise Stop(
            f"the checkout does not have {target}: fetch the target branch before this step"
        ) from exc
    if not gitrefs.contains(checkout, pull.head_sha, "HEAD"):
        raise Stop(
            f"#{pr} is at {pull.head_sha[:8]} and that is not checked out here: a newer push has a "
            "run of its own"
        )
    if not gitrefs.contains(checkout, base, "HEAD"):
        raise Stop(
            "what is checked out lacks commits of the target branch, so a plan of it would undo "
            "them: merge the target branch before you plan"
        )
    return base, pull.head_sha


def _plan(plan: Path, checkout: Path, to: Path) -> Path:
    """A copy outside the checkout, where a pull request could have put one."""
    if any(p.is_symlink() for p in (plan, *(plan.iterdir() if plan.is_dir() else ()))):
        raise Stop("the plan is a symbolic link")
    if not plan.exists():
        raise Stop(f"there is no plan at {plan}: did the job that writes it run?")
    where = plan.resolve()
    if where.is_relative_to(checkout) and gitrefs.tracked(checkout, where):
        raise Stop("the plan is a file of the repository: the pull request could have written it")
    if where.is_dir():
        return Path(shutil.copytree(where, to / "plans"))
    return Path(shutil.copyfile(where, to / "plan.json"))


def run(
    settings: Settings,
    scm: Discussion,
    repo: str,
    pr: int,
    checkout: Path,
    plan: Path,
    keep: Path | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> GateRun:
    top = gitrefs.toplevel(checkout).resolve()
    if keep and keep.exists():
        raise Stop(f"{keep} exists already")
    base, head = _commits(scm, pr, top)
    with tempfile.TemporaryDirectory(prefix="eg-job-") as tmp:  # only this user can read it
        here = Path(tmp)
        settings = dataclasses.replace(settings, runs_dir=here / "runs")
        plans = PlanFiles(_plan(plan, top, here))
        try:
            return Gate(
                settings,
                top,
                base,
                head,
                pr,
                repo,
                scm,
                clock,
                config_from_base=True,
                plans=plans,
            ).run()
        finally:  # also what a run that failed has written
            if keep and (here / "runs").is_dir():
                shutil.copytree(here / "runs", keep)
