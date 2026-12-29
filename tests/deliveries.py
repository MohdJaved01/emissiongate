"""A finished run of the sweep, its repository, and a code host in memory (ADR-0068)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from emissiongate.agents.validator import unified_diff
from emissiongate.config import Settings, load_settings
from emissiongate.contracts import CodeRef, PullRequestDraft, RunManifest
from emissiongate.core import delivery
from emissiongate.core.delivery import Opened
from emissiongate.core.ledger import Ledger
from emissiongate.core.policy import Policy
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.deliver import Deliverer, DeliveryRun
from emissiongate.orchestrator.evidence import About
from emissiongate.report import sanitize
from emissiongate.tools.scm import Approval, Kept, PullRequest, ScmError

NOW = datetime(2026, 10, 6, 10, 0, tzinfo=UTC)  # a Tuesday
REPO = "example/infra"
CONFIG = ".emissiongate/config.yml"
OLD = 'resource "aws_autoscaling_group" "web" {\n  max_size = 4\n}\n'
NEW = OLD.replace("4", "2")
ALLOWED = "version: 1\nsweep:\n  pull_requests: true\n"


def git(repo: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false")
    out = subprocess.run(["git", *who, "-C", str(repo), *args], check=True, capture_output=True)
    return out.stdout.decode().strip()


def commit(repo: Path, files: dict[str, str | None]) -> str:
    """Write (or remove) files and commit them; the commit."""
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        if text is None:
            (repo / name).unlink()
            continue
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(text.encode())
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "change", "--allow-empty")
    return git(repo, "rev-parse", "HEAD")


def shown(name: str, old: str, new: str) -> str:
    return sanitize.fence(unified_diff(name, old, new), "diff")


def draft(rid: str = "web", directory: str = "envs", **changes: Any) -> PullRequestDraft:
    d = PullRequestDraft(
        candidate_id=f"{rid}:rightsize",
        branch=delivery.branch(directory, rid, "rightsize", f"aws_autoscaling_group.{rid}"),
        title=f"Rightsize {rid}: m5.2xlarge to m5.xlarge (−98.2 kgCO2e/yr)",
        body_md=f"## What changes\n\nMade-up figures.\n\n{shown(f'{rid}.tf', OLD, NEW)}\n",
        files={f"{rid}.tf": NEW},
        labels=["emissiongate", "eg/rightsize"],
        status="drafted",
        base={f"{rid}.tf": delivery.git_blob(OLD.encode())},
        addresses=[f"aws_autoscaling_group.{rid}", f"aws_launch_template.{rid}"],
        measured_from=NOW - timedelta(days=36),
        kg_co2e_saved_yr=98.2,
        ledger_event_id=1,
    )
    return d.model_copy(update=changes)


def sweep(
    s: Settings,
    code: CodeRef | None,
    drafts: Sequence[PullRequestDraft],
    *,
    started: datetime = NOW - timedelta(days=1),
    state: str = "DONE",
    policy: str | None = None,
    text: str = "",
    origin: Any = "customer",
) -> Path:
    """The directory of a run, sealed as the sweep seals it. `text`: the files that people read say
    something else than the drafts."""
    name = "20261005T100000Z-offline-s42"
    folder = s.runs_dir / name
    (folder / "prs").mkdir(parents=True)
    ledger = Ledger(folder / "ledger.sqlite", name, lambda: started)
    ledger.append(state="SCOPED", kind="human_gate", detail={"approved_by": "somebody"})
    raw = Policy.from_docs(s.policy(), s.suppressions()).raw
    manifest = RunManifest(
        run_id=name,
        mode="offline",
        data_origin=origin,
        code=code,
        policy_sha256=policy or delivery.policy_key(raw),
        seed=42,
        started_at=started,
        finished_at=started,
        final_state="DONE",
        approved_by="somebody",
        coverage=1.0,
        counts={},
        llm={},
        repair_attempts=0,
        first_attempt_plan_success=1.0,
        factors_version="synthetic",
        methodology_version="1.2",
        models={},
        tofu_version=None,
        sci=None,
    )
    evidence.write(folder / "manifest.json", manifest)
    rows = [
        d.model_dump(mode="json") | {"resource_id": "x", "intervention": "rightsize"}
        for d in drafts
    ]
    for d in drafts:
        (folder / "prs" / f"{d.candidate_id.partition(':')[0]}.md").write_bytes(
            (text or d.body_md).encode()
        )
    (folder / "prs" / "index.json").write_text(json.dumps(rows), encoding="utf-8")
    evidence.seal(ledger, "sweep", s, started, About(state))
    return folder


@dataclass
class Host:
    """What GitHub would do, with the default branch of a real repository on the disk."""

    repo: Path
    kind: str = "github"
    usage: dict[str, float] = field(default_factory=lambda: {"requests": 0})
    branches: dict[str, dict[str, bytes]] = field(default_factory=dict)  # what each one changed
    bases: dict[str, str] = field(default_factory=dict)  # the commit that each one is from
    pulls: list[Opened] = field(default_factory=list)
    labels: dict[int, list[str]] = field(default_factory=dict)
    approved: list[Approval] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)  # the writes, in order
    fails: str = ""  # the write that gets no answer
    merges: list[PullRequest] = field(default_factory=list)
    kept: dict[str, list[tuple[Kept, str, bytes]]] = field(default_factory=dict)  # by name
    workflow: str = ".github/workflows/emissiongate-publish.yml"

    def _write(self, what: str) -> None:
        self.calls.append(what)
        if what == self.fails:
            raise ScmError(f"{what}: ReadTimeout", None, "unavailable")

    def default_branch(self) -> str:
        return "main"

    def head(self, branch: str) -> str | None:
        if branch == "main":
            return git(self.repo, "rev-parse", "main")
        return "b" * 40 if branch in self.branches else None

    def pulls_of(self, branch: str) -> list[Opened]:
        return [p for p in self.pulls if p.branch == branch]

    def ours(self, since: datetime) -> list[Opened]:
        return [
            p
            for p in self.pulls
            if p.outcome == "open" or max(p.created_at, p.closed_at or p.created_at) >= since
        ]

    def difference(self, base: str, branch: str) -> dict[str, str | None]:
        return {p: delivery.git_blob(c) for p, c in self.branches[branch].items()}

    def blob(self, branch: str, path: str) -> str | None:
        if path in self.branches[branch]:
            return delivery.git_blob(self.branches[branch][path])
        at = self.bases.get(branch, "main")
        shown = subprocess.run(
            ["git", "-C", str(self.repo), "show", f"{at}:{path}"], capture_output=True, check=False
        )
        return delivery.git_blob(shown.stdout) if shown.returncode == 0 else None

    def approvals(self, run: str) -> list[Approval]:
        return self.approved

    def closed_by(self, pr: int) -> str:
        return "a-reviewer"

    def merged(self, since: datetime) -> list[PullRequest]:
        return self.merges

    def artefacts(self, name: str) -> list[Kept]:
        return [k for k, _, _ in self.kept.get(name, [])]

    def _artefact(self, wanted: int, by_run: bool) -> tuple[Kept, str, bytes]:
        found = [x for xs in self.kept.values() for x in xs]
        return next(x for x in found if (x[0].run if by_run else x[0].id) == wanted)

    def origin_of(self, run: int) -> tuple[str, str]:
        return self._artefact(run, True)[1], self.workflow

    def download(self, artefact: int) -> bytes:
        return self._artefact(artefact, False)[2]

    def create_branch(self, name: str, sha: str) -> None:
        self._write("create_branch")
        assert name not in self.branches and sha == self.head("main")
        self.branches[name], self.bases[name] = {}, sha

    def commit(self, branch: str, path: str, content: bytes, replaces: str, message: str) -> str:
        self._write("commit")
        if (self.blob(branch, path) or "") != replaces:
            raise ScmError(f"PUT {path}: HTTP 409", 409)
        self.branches[branch][path] = content
        return "c" * 40

    def open(self, branch: str, base: str, title: str, body: str) -> tuple[int, str]:
        self._write("open")
        number = len(self.pulls) + 1
        self.pulls.append(Opened(number, branch, "open", NOW, body=body, url=f"https://x/{number}"))
        return number, f"https://x/{number}"

    def label(self, pr: int, labels: Sequence[str]) -> None:
        self._write("label")
        self.labels[pr] = list(labels)


def settings(tmp_path: Path) -> Settings:
    return replace(load_settings(tmp_path, ci=True), runs_dir=tmp_path / "runs")


class Case:
    """A repository with one directory, a run of it, and a host."""

    def __init__(self, tmp_path: Path, config: str | None = ALLOWED) -> None:
        self.s = settings(tmp_path)
        self.repo = tmp_path / "repo"
        files = {"envs/web.tf": OLD, "envs/api.tf": OLD, "README.md": "x\n"}
        self.sha = commit(self.repo, files | ({CONFIG: config} if config else {}))
        self.host = Host(self.repo)
        self.asked: list[list[str]] = []

    def approve(self, drafts: list[PullRequestDraft]) -> str:
        self.asked.append([x.candidate_id for x in drafts])
        return "a-person"

    def deliver(self, *drafts: PullRequestDraft, **how: object) -> DeliveryRun:
        code = CodeRef(commit=self.sha, directory="envs")
        folder = sweep(self.s, code, drafts or [draft()], **how)  # type: ignore[arg-type]
        return self.again(folder)

    def again(self, folder: Path) -> DeliveryRun:
        return Deliverer(
            self.s, folder, REPO, self.repo, self.host, self.approve, clock=lambda: NOW
        ).run()
