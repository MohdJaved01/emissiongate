"""A customer's repository and metrics for tests of the sweep. All values are synthetic."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HOURS = 35 * 24


def metrics_file(folder: Path, name: str, **changes: object) -> None:
    series = {
        "synthetic": False,
        "resource_id": name,
        "start": "2026-08-31T00:00:00Z",
        "hours": HOURS,
        "running": [6] * HOURS,
        "cpu": [0.1] * HOURS,
        "gpu": None,
        "requests": None,
    }
    (folder / "metrics").mkdir(exist_ok=True)
    text = json.dumps(series | changes)
    (folder / "metrics" / f"{name}.json").write_text(text, encoding="utf-8")


def commit(repo: Path, *names: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    for args in (("init", "-q"), ("add", *names), (*who, "commit", "-qm", "code")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True)
    return out.stdout.decode().strip()
