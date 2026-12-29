"""The prices of a run, for the gate and the sweep (ADR-0043)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from emissiongate.core import prices as price_file
from emissiongate.core.ledger import Ledger
from emissiongate.core.prices import Prices


def load(
    data_dir: Path, ledger: Ledger, state: str, agent: str, origin: str | None = None
) -> tuple[Prices | None, str | None]:
    """(prices, what is wrong with them). The customer's file comes before the demo's. One that
    cannot be used leaves the cost unknown and says so; carbon does not depend on it (ADR-0029)."""
    own, demo = data_dir / price_file.FILE, data_dir / price_file.SYNTHETIC_FILE
    # The demo's prices say nothing of a customer's estate, not even what a region offers.
    path = next((p for p in ((own,) if origin == "customer" else (own, demo)) if p.exists()), None)
    prices, problem, data = None, None, b""
    if path is not None:
        try:
            data = path.read_bytes()
            prices = price_file.parse(json.loads(data), is_synthetic=path == demo)
        except (OSError, ValueError, RecursionError) as exc:
            problem = f"{path.name} cannot be used, so the cost is unknown ({str(exc)[:200]})"
    ledger.append(
        state=state,
        kind="tool_call",
        agent=agent,
        tool="prices.load",
        detail={
            "found": path is not None,
            "sha256": hashlib.sha256(data).hexdigest() if data else None,
            "source": prices.source if prices else None,
            "as_of": prices.as_of if prices else None,
            "problem": problem,
        },
    )
    return prices, problem
