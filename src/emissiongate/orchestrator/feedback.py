"""`emissiongate sync-feedback`: what became of the sweep's pull requests, and the gate's
predictions for what was merged (ADR-0068, GATE §7).

It reads the code host and writes files. Only `propose` writes there: one pull request that adds
suppressions for what people rejected. What comes in an archive is data from somebody else: it is
checked against its evidence, and only names that this program writes are taken from it.
"""

from __future__ import annotations

import io
import secrets
import tempfile
import zipfile
import zlib
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from emissiongate.config import Settings
from emissiongate.contracts import (
    Delivery,
    Feedback,
    FeedbackRow,
    GatePrediction,
    PredictionRow,
)
from emissiongate.core import consumer, delivery, feedback
from emissiongate.core.consumer import ConfigError
from emissiongate.core.ledger import Ledger
from emissiongate.core.policyfile import Suppression, Sweep
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.configuration import FOLDER, WHOLE
from emissiongate.orchestrator.deliver import DELIVERY, Stop, allowed
from emissiongate.orchestrator.evidence import About, EvidenceError
from emissiongate.orchestrator.gate import record_usage
from emissiongate.report import sanitize
from emissiongate.tools import gitrefs
from emissiongate.tools.scm import Fixes, PullRequest, ScmError

STATE = "FEEDBACK"
CONFIG = f"{FOLDER}/{consumer.NAMES[0]}"
EVENT = "workflow_run"  # what starts the publish workflow
JUDGED = ("pass", "pass_with_warning", "ack_required", "accepted")
MAX_UNPACKED = 256 * 1024 * 1024
Approve = Callable[[list[Suppression]], str]


@dataclass
class FeedbackRun:
    feedback: Feedback
    run_dir: Path
    exit_code: int


@dataclass
class _Found:
    rows: list[FeedbackRow] = field(default_factory=list)
    predictions: list[PredictionRow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    suppressions_pr: str = ""


def _figures(runs: Path, repo: str) -> tuple[dict[int, feedback.Figure], list[str]]:
    """What was proposed in each pull request, by the records of `deliver` that are here. Made-up
    figures are never added to a customer's (invariant 12)."""
    out: dict[int, feedback.Figure] = {}
    notes = []
    for path in sorted(runs.glob(f"*/{DELIVERY}")):
        try:
            if evidence.check(path.parent).problems:
                raise EvidenceError("it is not as it was written")
            found = evidence.model(path, Delivery)
        except EvidenceError as exc:
            notes.append(f"{path.parent.name} is left out: {exc}"[:300])
            continue
        if found.repo != repo:
            continue
        for d in found.drafts:
            if None not in (d.number, d.kg_co2e_saved_yr, found.data_origin):
                out[d.number] = feedback.Figure(  # type: ignore[index]
                    d.kg_co2e_saved_yr,  # type: ignore[arg-type]
                    found.data_origin,  # type: ignore[arg-type]
                    found.sweep_run_id,
                    d.ledger_event_id,
                )
    if len({f.origin for f in out.values()}) > 1:
        out = {n: f for n, f in out.items() if f.origin == "customer"}
        notes.append("the figures of runs with synthetic data are left out")
    return out, notes


def unpack(raw: bytes, into: Path) -> Path:
    """The one run in an archive of `publish`. Names that this program does not write are refused,
    so nothing is written outside `into`."""
    into.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            files = [i for i in z.infolist() if not i.is_dir()]
            if len(files) > evidence.MAX_FILES or sum(i.file_size for i in files) > MAX_UNPACKED:
                raise EvidenceError("the archive is too large")
            for i in files:
                if not evidence.PATH.fullmatch(i.filename):
                    raise EvidenceError(f"the archive has an unexpected name {i.filename[:80]!r}")
                target = into / i.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(i) as f:
                    data = f.read(i.file_size + 1)
                if len(data) != i.file_size:
                    raise EvidenceError("the archive is not as it says")
                target.write_bytes(data)
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
        OSError,
        RuntimeError,
        ValueError,
    ) as exc:
        if isinstance(exc, EvidenceError):
            raise
        raise EvidenceError(f"the archive cannot be read ({type(exc).__name__})") from None
    runs = [p for p in into.iterdir() if p.is_dir()]
    if len(runs) != 1:
        raise EvidenceError("the archive does not have one run")
    return runs[0]


def _prediction(
    host: Fixes, repo: str, pr: PullRequest, tmp: Path, workflow: str
) -> tuple[str, bytes]:
    """(status, the prediction of the gate for the commit that was merged). It is taken from what
    `publish` kept. The artefact of `evaluate` comes from the pull request's own workflow, so that
    one only says which run to look for."""
    named = host.artefacts(f"emissiongate-gate-{pr.number}")
    evaluated = [k for k in named if k.head_sha == pr.head_sha]
    expired = any(k.expired for k in evaluated)
    for run in dict.fromkeys(k.run for k in evaluated):
        for k in host.artefacts(f"emissiongate-publish-{run}"):
            if host.origin_of(k.run) != (EVENT, f".github/workflows/{workflow}"):
                continue  # anybody can upload one with this name, from another workflow
            if k.expired:
                expired = True
                continue
            folder = unpack(host.download(k.id), tmp / str(k.id))
            checked = evidence.check(folder)
            if checked.problems or checked.evidence.kind != "publish":
                raise EvidenceError("the record of the gate is not as it was written")
            if checked.evidence.status not in JUDGED:
                continue  # `publish` refused it, and keeps what it refused
            path = folder / evidence.KEPT / "prediction.json"
            if not path.is_file():
                continue
            found = evidence.model(path, GatePrediction)
            if (found.repo, found.pr_number, found.head_sha) != (repo, pr.number, pr.head_sha):
                raise EvidenceError("the prediction is for something else")
            return "fetched", path.read_bytes()
    return ("prediction_expired" if expired else "no_prediction"), b""


def _predictions(
    host: Fixes, repo: str, since: datetime, into: Path, ledger: Ledger, workflow: str
) -> list[PredictionRow]:
    out = []
    for pr in host.merged(since):
        target = into / f"{pr.number}-{pr.head_sha[:12]}" / "prediction.json"
        status, reason, raw = "here_already", "", b""
        if not target.is_file():
            try:
                with tempfile.TemporaryDirectory(prefix="eg-prediction-") as tmp:
                    status, raw = _prediction(host, repo, pr, Path(tmp), workflow)
            except EvidenceError as exc:
                status, reason = "unusable", str(exc)[:300]
        if raw:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        ledger.append(
            state=STATE,
            kind="tool_call",
            agent="reporter",
            tool=f"{host.kind}.prediction",
            detail={"pr": pr.number, "status": status, "reason": reason},
        )
        out.append(
            PredictionRow(pr_number=pr.number, head_sha=pr.head_sha, status=status, reason=reason)  # type: ignore[arg-type]
        )
    return out


def _propose(
    s: Settings,
    ledger: Ledger,
    host: Fixes,
    checkout: Path,
    now: datetime,
    tmp: Path,
    approve: Approve,
    out: _Found,
) -> None:
    """One pull request with a suppression for each rejection that has none yet."""
    into = host.default_branch()
    head = host.head(into)
    if head is None:
        raise Stop(f"the repository has no commit on {into}")
    policy = allowed(s, checkout, head, tmp, ledger)
    if why := delivery.stopped(Sweep.model_validate(policy.raw.get("sweep") or {}), now):
        raise Stop(why, 0)
    rejected, unclear = feedback.new_rejections(out.rows, policy.suppressions)
    if unclear:
        out.notes.append(
            "not certain what they were about, so no suppression is proposed: "
            + ", ".join(f"#{n}" for n in unclear)
        )
    if not rejected:
        raise Stop("no rejection is without a suppression", 0)
    name = feedback.branch(r.number for r in rejected)
    for o in host.ours(now):
        if o.branch.startswith(delivery.FEEDBACK) and o.outcome == "open":
            raise Stop(f"#{o.number} with suppressions is still open", 0)
    if why := delivery.seen_before(name, host.pulls_of(name)):
        raise Stop(why, 0)
    entries = [
        feedback.suppression(r, host.closed_by(r.number), now.date())
        for r in sorted(rejected, key=lambda r: r.number)
    ]
    if any(gitrefs.read_blob(checkout, head, f"{FOLDER}/{w}") is not None for w in WHOLE.values()):
        raise Stop(f"{FOLDER} has a whole policy, so a person has to add them there")
    old = gitrefs.read_blob(checkout, head, CONFIG)
    new = feedback.add(old, entries)
    if new is None:
        raise Stop(f"{CONFIG} cannot be changed for certain, so a person has to add them")
    who = approve(entries)
    ledger.append(
        state=STATE,
        kind="human_gate",
        detail={"gate": "Gate 1: propose suppressions", "approved_by": who},
    )
    title = f"Suppress {len(entries)} suggestion(s) that were rejected"
    listed = "\n".join(
        f"- {sanitize.code(e.resource_id)}, {e.intervention}: {e.label}, {r.url}"
        for e, r in zip(entries, sorted(rejected, key=lambda r: r.number), strict=True)
    )
    body = (
        "These pull requests of the sweep were closed with a label that says why. With this change "
        f"it does not suggest them again until {entries[0].until.isoformat()}.\n\n{listed}\n\n---\n"
        f"Opened by `emissiongate sync-feedback`, approved by {sanitize.code(who)}. A person "
        "merges it or closes it.\n"
    )

    def wrote(tool: str, **detail: str | int) -> None:
        ledger.append(
            state=STATE,
            kind="tool_call",
            agent="reporter",
            tool=f"{host.kind}.{tool}",
            detail={"branch": name} | detail,
        )

    done = {}
    replaces = delivery.git_blob(old) if old is not None else ""
    if host.head(name) is None:
        host.create_branch(name, head)
        wrote("create_branch", sha=head)
    else:
        done = host.difference(head, name)
        if done not in ({}, {CONFIG: delivery.git_blob(new)}):
            raise Stop(f"the branch {name} is there with something else in it; delete it first")
        if not done and (host.blob(name, CONFIG) or "") != replaces:
            raise Stop(f"the branch {name} is there from an earlier time; delete it first")
    if CONFIG not in done:
        wrote("commit", path=CONFIG, sha=host.commit(name, CONFIG, new, replaces, title))
    number, url = host.open(name, into, title, body)
    wrote("open", number=number, url=url, suppressions=len(entries))
    out.suppressions_pr = url


def run(
    s: Settings,
    repo: str,
    host: Fixes,
    days: int,
    *,
    checkout: Path | None = None,
    approve: Approve | None = None,
    predictions: Path | None = None,
    workflow: str = "emissiongate-publish.yml",
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FeedbackRun:
    """With `approve` it proposes suppressions, read from and written for `checkout`'s repository.
    With `predictions` it fetches the gate's into that directory."""
    now = clock()
    run_id = f"{now.strftime('%Y%m%dT%H%M%SZ')}-feedback-{secrets.token_hex(3)}"
    run_dir = s.runs_dir / run_id
    run_dir.mkdir(parents=True)
    with closing(Ledger(run_dir / "ledger.sqlite", run_id, clock)) as ledger:
        out, code = _Found(), 0
        since = now - timedelta(days=days)
        try:
            figures, out.notes = _figures(s.runs_dir, repo)
            ours = [o for o in host.ours(since) if not o.branch.startswith(delivery.FEEDBACK)]
            out.rows = [feedback.row(o, figures) for o in ours]
            ledger.append(
                state=STATE,
                kind="tool_call",
                agent="reporter",
                tool=f"{host.kind}.ours",
                detail={"since": since.isoformat(), "pull_requests": len(ours)},
            )
            if predictions is not None:
                out.predictions = _predictions(host, repo, since, predictions, ledger, workflow)
            if approve is not None and checkout is not None:
                with tempfile.TemporaryDirectory(prefix="eg-feedback-") as tmp:
                    _propose(s, ledger, host, checkout, now, Path(tmp), approve, out)
        except Stop as exc:
            out.notes.append(str(exc))
            code = exc.code
        except (ConfigError, gitrefs.GitError) as exc:
            out.notes.append(str(exc)[:500])
            code = 1
        except ScmError as exc:
            out.notes.append(f"GitHub: {exc}"[:500])
            code = 2
        if code:
            detail = {"reason": out.notes[-1], "exit_code": code}
            ledger.append(state=STATE, kind="error", detail=detail)
        record_usage(ledger, host, STATE)
        known = [r for r in out.rows if r.kg_co2e_saved_yr is not None]
        merged = [r for r in known if r.outcome == "merged"]
        found = Feedback(
            run_id=run_id,
            created_at=now,
            repo=repo,
            data_origin=known[0].data_origin if known else None,
            rows=out.rows,
            proposed_kg_co2e_yr=sum(r.kg_co2e_saved_yr or 0.0 for r in known),
            merged_kg_co2e_yr=sum(r.kg_co2e_saved_yr or 0.0 for r in merged),
            without_figure=len(out.rows) - len(known),
            predictions=out.predictions,
            suppressions_pr=out.suppressions_pr,
            notes=out.notes,
        )
        evidence.write(run_dir / "feedback.json", found)
        evidence.seal(ledger, "feedback", s, clock(), About("failed" if code else "done", repo))
        return FeedbackRun(found, run_dir, code)
