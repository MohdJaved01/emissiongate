"""`run --resume`: a new run that takes the finished fixes of one that was stopped (ADR-0070).

A finished fix is an event of the ledger with all that is needed to draft it again, so a run that
was killed has it too. It is taken only if the same program would do the same work again.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from emissiongate import __version__
from emissiongate.agents.context import RunContext
from emissiongate.agents.validator import Validation
from emissiongate.contracts import Candidate, CodeRef, Frozen, PatchDecision, PlanResult, Resource
from emissiongate.core import ledger as ledgers
from emissiongate.core.delivery import policy_key
from emissiongate.core.ledger import LedgerReadError, canonical_json, sha256_text

TOOL = "candidate.finished"
MAX_PAYLOAD = 16 * 1024 * 1024


class ResumeError(ValueError):
    """Nothing can be taken from that run."""


@dataclass(frozen=True)
class Said:
    """The text of a draft: from the model, or a template."""

    narrative: str
    risks: list[str]
    source: str


class Finished(Frozen):
    """A fix that was planned and passed."""

    key: str  # of everything that it depends on
    decided_by: str
    decision: PatchDecision
    attempts: list[PlanResult] = Field(min_length=1)
    files: dict[str, str] = Field(min_length=1)
    base: dict[str, str]
    addresses: list[str]
    diff: str
    narrative: str
    risks: list[str]
    narrative_source: str


@dataclass(frozen=True)
class Earlier:
    """What a stopped run finished, by key, each with the number of its event."""

    run_id: str
    head: str
    finished: dict[str, tuple[int, Finished]]


def key(
    ctx: RunContext,
    candidate: Candidate,
    resource: Resource,
    code: CodeRef | None,
    models: dict[str, str],
    tools: str,
) -> str:
    """The same only if a run now would decide, plan and write the same."""
    where: Any = code.model_dump() if code else _files(ctx.estate_dir)
    return sha256_text(
        canonical_json(
            {
                "version": __version__,
                "factors": ctx.factors.sha256,
                "policy": policy_key(ctx.policy.raw),
                "mode": ctx.mode,
                "models": models,
                "tools": tools,  # OpenTofu and its providers
                "suppressions": [s.model_dump(mode="json") for s in ctx.policy.suppressions],
                "inject": list(ctx.inject),
                "origin": ctx.origin,
                "code": where,
                "candidate": candidate.model_dump(mode="json"),
                "resource": resource.model_dump(mode="json"),
            }
        )
    )


def _files(folder: Path) -> dict[str, str]:
    """The demo's code is in no commit."""
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.iterdir())
        if p.is_file()
    }


def record(ctx: RunContext, k: str, cand: Candidate, v: Validation, by: str, said: Said) -> None:
    done = Finished(
        key=k,
        decided_by=by,
        decision=v.decision,
        attempts=v.attempts,
        files=v.files,
        base=v.base,
        addresses=v.addresses,
        diff=v.diff,
        narrative=said.narrative,
        risks=said.risks,
        narrative_source=said.source,
    )
    ctx.ledger.append(
        state=ctx.state,
        kind="decision",
        agent="orchestrator",
        tool=TOOL,
        payload=done.model_dump(mode="json"),
        detail={"candidate_id": cand.candidate_id},
    )


def read(runs_dir: Path, run_id: str) -> Earlier:
    """The finished fixes of a run that was stopped. Its ledger has to be as it was written."""
    folder = runs_dir / run_id
    if Path(run_id).name != run_id or run_id in (".", "..") or not folder.is_dir():
        raise ResumeError(f"there is no run {run_id[:100]!r} in {runs_dir}")
    path = folder / "ledger.sqlite"
    try:
        checked = ledgers.verify(path)
        rows = ledgers.rows(path) if not checked.problems else []
    except LedgerReadError as exc:
        raise ResumeError(str(exc)) from exc
    if checked.problems or checked.run_id != run_id:
        raise ResumeError(f"its ledger is not as it was written: {'; '.join(checked.problems)}")
    if not any(r["state"] == "SCOPED" for r in rows):
        raise ResumeError("it is not a run of the sweep")
    if any(r["kind"] == "transition" and r["state"] == "DONE" for r in rows):
        raise ResumeError("it finished, so there is nothing to go on with")
    found: dict[str, tuple[int, Finished]] = {}
    for r in rows:
        if r["tool"] == TOOL:
            done = _finished(folder / "blobs" / f"{r['payload_sha256']}.json")
            found[done.key] = (r["seq"], done)
    return Earlier(run_id, checked.head, found)


def _finished(path: Path) -> Finished:
    try:
        if path.stat().st_size > MAX_PAYLOAD:
            raise ResumeError("a finished fix in its ledger is too large")
        return Finished.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValidationError, ValueError, RecursionError) as exc:
        if isinstance(exc, ResumeError):
            raise
        raise ResumeError("a finished fix in its ledger cannot be read") from exc


def taken(
    ctx: RunContext, earlier: Earlier, k: str, cand: Candidate
) -> tuple[Validation, str, Said] | None:
    """The fix with this key, if that run finished it. The new ledger says where it is from."""
    if k not in earlier.finished:
        return None
    seq, done = earlier.finished[k]
    event = ctx.ledger.append(
        state=ctx.state,
        kind="decision",
        agent="orchestrator",
        tool="candidate.taken",
        payload=done.model_dump(mode="json"),
        detail={
            "candidate_id": cand.candidate_id,
            "from_run": earlier.run_id,
            "from_event": seq,
            "from_ledger": earlier.head,
        },
    )
    v = Validation(
        candidate=cand,
        decision=done.decision,
        attempts=list(done.attempts),
        files=dict(done.files),
        base=dict(done.base),
        addresses=list(done.addresses),
        diff=done.diff,
        ok=True,
        event_ids=[event.seq],
    )
    return v, done.decided_by, Said(done.narrative, list(done.risks), done.narrative_source)


__all__ = ["Earlier", "Finished", "ResumeError", "Said", "key", "read", "record", "taken"]
