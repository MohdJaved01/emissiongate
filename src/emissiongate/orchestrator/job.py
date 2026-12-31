"""The gate as one job of a pipeline that has already planned: GitLab, Jenkins (ADR-0072).

GitHub can run a second workflow that a pull request cannot change. Where there is no such thing,
the job itself is the check, so it runs nothing from the pull request: it reads a plan. Whether the
job can be trusted depends on who may change the pipeline's definition (docs/PIPELINES.md).

The platform says which commit the pull request is at, where it goes and which commit that branch is
at. The job's variables and the checkout's branches are not asked: others can set them.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import tempfile
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

from emissiongate.config import Settings
from emissiongate.contracts import Refused
from emissiongate.core.ledger import Ledger
from emissiongate.orchestrator.gate import Gate, GateRun, PlanFiles
from emissiongate.tools import gitrefs
from emissiongate.tools.scm import Discussion, ScmError

STATE = "ANALYSED"


class Stop(ValueError):
    """The job cannot give a result for this pull request."""

    def __init__(self, message: str, code: Refused) -> None:
        super().__init__(message)
        self.code: Refused = code


def _copied(plan: Path, checkout: Path, to: Path) -> Path:
    """A copy outside the checkout, where a pull request could have put one."""
    if plan.is_symlink():
        raise Stop("the plan is a symbolic link", "untrusted_input")
    if not plan.exists():
        raise Stop(
            f"there is no plan at {plan}: did the job that writes it run?", "evaluation_unusable"
        )
    where = plan.resolve()
    if where.is_relative_to(checkout) and gitrefs.tracked(checkout, where):
        raise Stop(
            "the plan is a file of the repository: the pull request could have written it",
            "untrusted_input",
        )
    if where.is_file():
        return Path(shutil.copyfile(where, to / "plan.json"))
    inside = sorted(where.iterdir()) if where.is_dir() else [where]
    if any(p.is_symlink() or not p.is_file() for p in inside):
        raise Stop(
            "the directory of plans has something else than files in it", "evaluation_unusable"
        )
    (to / "plans").mkdir()
    for p in inside:
        shutil.copyfile(p, to / "plans" / p.name)
    return to / "plans"


class JobGate(Gate):
    """A gate that first asks the platform what it is to look at. All of it is in the ledger."""

    def __init__(
        self,
        settings: Settings,
        scm: Discussion,
        repo: str,
        pr: int,
        targets: Sequence[str],
        checkout: Path,
        plan: Path,
        here: Path,
        clock: Callable[[], datetime],
    ) -> None:
        super().__init__(settings, checkout, "", "", pr, repo, scm, clock, config_from_base=True)
        self._asked, self._targets, self._plan, self._here = scm, targets, plan, here
        self._checkout = checkout

    def _open_ledger(self, run_id: str, opened: ExitStack) -> tuple[Path, Ledger]:
        run_dir, ledger = super()._open_ledger(run_id, opened)
        try:
            self.base_ref, self.head_ref = self._commits(ledger)
            self.plans = PlanFiles(_copied(self._plan, self._checkout, self._here))
        except (Stop, ScmError) as exc:
            code = exc.code if isinstance(exc, Stop) else "platform_unavailable"
            ledger.append(
                state="REFUSED",
                kind="error",
                payload={"reason": str(exc)[:500]},
                detail={"pr": self.pr, "code": code},
            )
            self._seal(ledger, "refused", head_sha=self.head_ref, code=code)
            raise
        return run_dir, ledger

    def _said(self, ledger: Ledger, tool: str, **detail: object) -> None:
        kind = {"kind": "tool_call", "agent": "reporter"}
        ledger.append(state=STATE, tool=f"{self._asked.kind}.{tool}", detail=detail, **kind)  # type: ignore[arg-type]

    def _commits(self, ledger: Ledger) -> tuple[str, str]:
        """(the target's commit, the pull request's), if what is checked out is their merge."""
        pr = self.pr
        pull = self._asked.pull(pr)
        self._said(
            ledger, "pull", pr=pr, open=pull.open, head=pull.head_sha, base_ref=pull.base_ref[:100]
        )
        if not pull.open:
            raise Stop(f"#{pr} is not open", "head_moved")
        if pull.base_ref not in self._targets:  # its author could have made it, with a policy
            raise Stop(
                f"#{pr} goes to {pull.base_ref[:100]!r}, which is not a branch this job is for",
                "workflow_untrusted",
            )
        base = self._asked.tip(pull.base_ref)
        self._said(ledger, "tip", base_ref=pull.base_ref[:100], sha=base)
        if not gitrefs.contains(self._checkout, pull.head_sha, "HEAD"):
            raise Stop(
                f"#{pr} is at {pull.head_sha[:8]} and that is not checked out here: a newer push "
                "has a run of its own",
                "head_moved",
            )
        if not gitrefs.contains(self._checkout, base, "HEAD"):
            raise Stop(
                f"what is checked out lacks commits of {pull.base_ref[:100]!r}, so a plan of it "
                "would undo them: update the branch, or start a new pipeline if it merges by "
                "itself",
                "head_moved",
            )
        try:
            same = gitrefs.is_merge(self._checkout, base, pull.head_sha, self._here / "merged")
        except gitrefs.GitError as exc:
            raise Stop(f"it cannot be told what merging gives: {exc}", "head_moved") from None
        if not same:
            raise Stop(
                f"what is checked out is not #{pr} merged into {pull.base_ref[:100]!r}: it has "
                "other changes too",
                "head_moved",
            )
        return base, pull.head_sha


def run(
    settings: Settings,
    scm: Discussion,
    repo: str,
    pr: int,
    targets: Sequence[str],
    checkout: Path,
    plan: Path,
    keep: Path | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> GateRun:
    top = gitrefs.toplevel(checkout).resolve()
    if keep and keep.exists():
        raise Stop(f"{keep} exists already", "untrusted_input")
    with tempfile.TemporaryDirectory(prefix="eg-job-") as tmp:  # only this user can read it
        here = Path(tmp)
        runs = here / "runs"
        # The job starts in the checkout, so the usual places for these would be the pull request's.
        paths = {"runs_dir": runs, "predictions_dir": runs / "predictions"}
        for name in ("data_dir", "tofu_plugin_dir"):
            if not os.environ.get(f"EG_{name.upper()}"):
                paths[name] = here / name
        settings = dataclasses.replace(settings, **paths)  # type: ignore[arg-type]
        try:
            return JobGate(settings, scm, repo, pr, targets, top, plan, here, clock).run()
        finally:  # also what a run that failed has written
            if keep and runs.is_dir():
                shutil.copytree(runs, keep)
