"""One run of the gate on a plan file, evaluate and publish, in a process of its own so that its
peak memory is known. No network: the platform is a stand-in."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import ClassVar

from emissiongate.config import load_settings
from emissiongate.orchestrator.gate import Gate, PlanFiles
from emissiongate.orchestrator.publish import Publisher
from emissiongate.tools.scm import ChangedFile, PullRequest

BASE, HEAD, REPO = "b" * 40, "a" * 40, "owner/large"


class Platform:
    kind = "stand-in"
    usage: ClassVar[dict[str, float]] = {}

    def __init__(self) -> None:
        self.comment = self.summary = ""

    def pull(self, pr: int) -> PullRequest:
        return PullRequest(pr, True, HEAD, "main", 1, "bob")

    def commit_pulls(self, sha: str) -> list[PullRequest]:
        return [self.pull(7)]

    def pull_files(self, pr: int) -> list[ChangedFile]:
        return [ChangedFile("main.tf")]

    def acceptance(self, pr: int, label: str, head_sha: str) -> tuple[None, None]:
        return None, None

    def upsert_comment(self, pr: int, body: str) -> str:
        self.comment = body
        return "https://example.invalid/comment"

    def set_check(self, sha, name, conclusion, title, summary, annotations=(), run_id="") -> str:
        self.summary = summary
        return "https://example.invalid/check"


def peak_bytes() -> int:
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024  # Linux counts in KiB


def main() -> None:
    plan, here = Path(sys.argv[1]), Path(sys.argv[2])
    settings, plans = load_settings(here, ci=True), PlanFiles(plan)
    started = time.monotonic()
    run = Gate(settings, here / "estate", BASE, HEAD, 7, REPO, plans=plans).run()
    evaluated, platform = time.monotonic(), Platform()
    published = Publisher(settings, run.run_dir, REPO, HEAD, platform, "main").run()
    out = {
        "status": run.result.status,
        "published": published.status,
        "changes": len(run.result.changes),
        "quantified": sum(p.quantified for p in run.result.projections),
        "comment_characters": len(platform.comment),
        "summary_characters": len(platform.summary),
        "evaluate_seconds": round(evaluated - started, 1),
        "publish_seconds": round(time.monotonic() - evaluated, 1),
        "peak_mib": peak_bytes() >> 20,
    }
    print(json.dumps(out))


if __name__ == "__main__":
    main()
