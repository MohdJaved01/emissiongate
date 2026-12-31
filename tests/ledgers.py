"""Reading what a run recorded."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from emissiongate.contracts import LedgerEvent
from emissiongate.core.ledger import Ledger


def events(run_dir: Path) -> list[LedgerEvent]:
    with closing(Ledger(run_dir / "ledger.sqlite", "read", lambda: datetime.now(UTC))) as ledger:
        return ledger.events()
