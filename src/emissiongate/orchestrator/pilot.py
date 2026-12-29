"""Read finished runs for `evidence summary` (docs/PILOT.md)."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from emissiongate.contracts import GateEvaluation, GateResult, PilotSummary
from emissiongate.core import pilot
from emissiongate.orchestrator import evidence

MAX_MERGED_BYTES = 32 * 1024 * 1024


class _Merged(BaseModel):
    """One entry of `gh pr list --state merged --json number,headRefOid`."""

    model_config = ConfigDict(extra="ignore")
    number: int = Field(ge=1)
    headRefOid: str = Field(pattern=r"^[0-9a-f]{40,64}$")


def find(folder: Path) -> list[Path]:
    """The publish runs in a directory: itself, or below it as artefacts are downloaded."""
    if (folder / evidence.EVIDENCE).is_file():
        return [folder]
    if not folder.is_dir():
        raise evidence.EvidenceError(f"{folder} is not a directory")
    found = [d for pattern in ("*", "*/*") for d in sorted(folder.glob(pattern))]
    return [d for d in found if (d / evidence.EVIDENCE).is_file() and d.name != evidence.KEPT]


def _run(folder: Path) -> pilot.Run | None:
    checked = evidence.check(folder)
    found = checked.evidence
    if checked.problems:
        raise evidence.EvidenceError(
            f"{folder.name} is not as it was written: {checked.problems[0]}"
        )
    if found.kind != "publish":
        return None
    evaluation, result = folder / evidence.KEPT / evidence.EVALUATION, folder / evidence.RESULT
    ev = evidence.model(evaluation, GateEvaluation) if evaluation.is_file() else None
    return pilot.Run(
        at=found.created_at,
        repo=found.repo,
        pr=found.pr_number,
        evidence_sha256=checked.sha256,
        factors=found.engine.factors_version or "",
        code=found.reason_code,
        result=evidence.model(result, GateResult) if result.is_file() else None,
        seconds=ev.runtime_s if ev else None,
    )


def merged(path: Path) -> dict[int, str]:
    try:
        if path.stat().st_size > MAX_MERGED_BYTES:
            raise ValueError("it is too large")
        found = TypeAdapter(list[_Merged]).validate_python(json.loads(path.read_bytes()))
    except (OSError, ValueError, ValidationError, RecursionError) as exc:
        why = "it is not a list with `number` and `headRefOid`"
        raise evidence.EvidenceError(f"{path.name} cannot be used: {why}") from exc
    return {m.number: m.headRefOid for m in found}


def summarise(folders: list[Path], merges: Path | None = None) -> PilotSummary:
    runs = [run for folder in folders for d in find(folder) if (run := _run(d))]
    try:
        return pilot.summarise(runs, None if merges is None else merged(merges))
    except pilot.PilotError as exc:
        raise evidence.EvidenceError(str(exc)) from exc
