"""Compares our figure for a bill with AWS's own carbon report (METHODOLOGY §4, ADR-0046)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from emissiongate.config import Settings
from emissiongate.contracts import Reconciliation
from emissiongate.core import reconcile as core
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.ledger import Ledger
from emissiongate.core.methodology import METHODOLOGY_VERSION
from emissiongate.core.policy import Policy
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.evidence import About
from emissiongate.tools import aws_carbon

STATE = "RECONCILING"


def _sha256(path: Path) -> str:
    """Of the files of an export with their names, in order."""
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    whole = hashlib.sha256()
    for file in files:
        whole.update(file.name.encode() + b"\0")
        with file.open("rb") as fh:
            while chunk := fh.read(1 << 20):
                whole.update(chunk)
    return whole.hexdigest()


def run(
    settings: Settings,
    policy: Policy,
    bill: Path,
    carbon: Path,
    out: Path,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Reconciliation:
    now = clock()
    run_id = f"{now.strftime('%Y%m%dT%H%M%SZ')}-reconciliation"
    factors = Factors.load(settings.factors_dir / FACTORS_FILE)
    usage, aws, models, both, one = aws_carbon.read(bill, carbon)
    if (out / "ledger.sqlite").exists():  # a chain is of one run
        raise aws_carbon.ExportError(f"{out} has the result of another run; name a new directory")
    ledger = Ledger(out / "ledger.sqlite", run_id, clock)
    try:
        for tool, path in (("bill.load", bill), ("aws_carbon.load", carbon)):
            detail = {"sha256": _sha256(path)}
            ledger.append(state=STATE, kind="tool_call", tool=tool, detail=detail)  # type: ignore[arg-type]
        rows, left_out = core.rows(factors, usage, aws, policy.gate)
        result = Reconciliation(
            created_at=now,
            factor_version=factors.version,
            methodology_version=METHODOLOGY_VERSION,
            data_origin=settings.data_origin,
            aws_model_versions=models,
            ledger_run_id=run_id,
            accounts_compared=both,
            accounts_left_out=one,
            left_out=left_out,
            rows=rows,
        )
        event = ledger.append(
            state=STATE,
            kind="decision",
            payload=result.model_dump(mode="json"),
            detail={
                "rows": len(result.rows),
                "factor_version": factors.version,
                "methodology_version": METHODOLOGY_VERSION,
                "tier": result.tier,
            },
        )
        result = result.model_copy(update={"ledger_event_id": event.seq})
        text = result.model_dump_json(indent=1) + "\n"
        (out / "reconciliation.json").write_text(text, encoding="utf-8", newline="\n")
        # The directory is the user's choice, so only what this run wrote is listed.
        names = ("ledger.sqlite", "blobs", "reconciliation.json")
        evidence.seal(ledger, "reconcile", settings, now, About("done"), factors, names)
        return result
    finally:
        ledger.close()
