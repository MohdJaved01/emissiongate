"""Make `tests/compat/<version>/run` with the code of a released version (docs/RELEASING.md):

    git archive v0.6.2 src | tar -x -C DIR && mkdir DIR/work
    python tests/compat/make.py DIR DIR/work && mv DIR/work/published/* tests/compat/0.6/run

A third argument is another region than Ireland: `run-us` of 0.9 was made with `us-east-1`.
DIR becomes part of the record, so take one without a name in it. Never made again by a later
version: that it is still readable is what `tests/unit/test_compat.py` is for.
"""

from __future__ import annotations

import dataclasses
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

OLD, WORK = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
REGION = sys.argv[3] if len(sys.argv) > 3 else "eu-west-1"
sys.modules["pyarrow"] = None  # type: ignore[assignment]  # CodeCarbon's; the gate needs none
sys.path[:0] = [str(OLD / "src"), str(Path(__file__).resolve().parents[1])]

import plandocs as d  # noqa: E402

import emissiongate  # noqa: E402
from emissiongate.config import load_settings  # noqa: E402
from emissiongate.orchestrator.gate import Gate, PlanFiles  # noqa: E402
from emissiongate.orchestrator.publish import Publisher  # noqa: E402
from emissiongate.tools.scm import ChangedFile, PullRequest  # noqa: E402

BASE, HEAD, REPO = "b" * 40, "a" * 40, "example/estate"
GROUP, TEMPLATE = "aws_autoscaling_group.web", "aws_launch_template.t"
ODD = {"region": "eu-west-1", "instance_type": "x9.mega"}
PLAN = d.plan(
    [
        d.change(GROUP, "update", d.asg(2), d.asg(60)),
        d.change(TEMPLATE, "no-op", d.template(), d.template()),
        d.change("aws_instance.odd", "create", None, ODD),
    ],
    configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
)


class Platform:
    """Someone has accepted the change. Nothing is sent anywhere."""

    kind = "github"

    def __init__(self) -> None:
        self.usage: dict[str, float] = {}

    def pull(self, pr: int) -> PullRequest:
        return PullRequest(pr, True, HEAD, "main", 1, "bob")

    def commit_pulls(self, sha: str) -> list[PullRequest]:
        return [self.pull(7)]

    def pull_files(self, pr: int) -> list[ChangedFile]:
        return [ChangedFile("main.tf", None, None)]

    def acceptance(self, pr: int, label: str, head_sha: str = "") -> tuple:
        found = label == "eg/carbon-accepted"
        return ("alice", "Needed for the launch in May") if found else (None, None)

    def upsert_comment(self, pr: int, body: str) -> str:
        return "https://github.com/c/1"

    def set_check(self, *args: object, **kwargs: object) -> str:
        return "https://github.com/r/1"


def clock() -> datetime:
    return datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


os.environ["EG_DATA_ORIGIN"] = "synthetic"
(WORK / "estate" / ".git").mkdir(parents=True)
plan = WORK / "plan.json"
plan.write_bytes(d.raw(PLAN).replace(b"eu-west-1", REGION.encode()))
settings = dataclasses.replace(
    load_settings(WORK, ci=True), runs_dir=WORK / "runs", data_dir=WORK / "none"
)
run = Gate(
    settings, WORK / "estate", BASE, HEAD, pr=7, repo=REPO, plans=PlanFiles(plan), clock=clock
).run()
later = dataclasses.replace(settings, runs_dir=WORK / "published")
done = Publisher(later, run.run_dir, REPO, HEAD, Platform(), "main", clock=clock).run()
assert (run.result.status, done.status) == ("ack_required", "accepted")
sys.stdout.write(f"{emissiongate.__version__}: {done.run_dir}\n")
