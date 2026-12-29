"""Run the commands of docs/QUICKSTART.md as they stand there (ADR-0064).

    python3 scripts/check_quickstart.py NEW_DIR

A block is marked by a comment before it, such as `<!-- quickstart: local -->`. Needs Docker and
network, so CI runs it and the tests do not. Standard library only.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCK = re.compile(r"(?m)^<!-- quickstart: (\w+) -->\n```bash\n(.*?)^```$", re.S)
LIMIT_SECONDS = 600


def blocks(page: str) -> dict[str, str]:
    return dict(BLOCK.findall(page))


def _run(script: str, folder: Path, seconds: float) -> str:
    done = subprocess.run(  # noqa: S603 the page's own commands are what is tested
        ["bash", "-euo", "pipefail", "-c", script],  # noqa: S607 the runner's own bash
        cwd=folder,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        timeout=seconds,
        check=True,
    )
    return done.stdout


def main() -> int:
    if len(sys.argv) != 2:
        sys.stderr.write(f"usage: {sys.argv[0]} NEW_DIR\n")
        return 2
    folder, started = Path(sys.argv[1]), time.monotonic()
    found = blocks((ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8"))
    folder.mkdir(parents=True)

    # Somebody who has no repository of their own: both blocks, one after the other, in one shell.
    said = _run(found["example"] + found["local"], folder, LIMIT_SECONDS)
    sys.stdout.write(said)
    if "kgCO2e" not in said or "Not evaluated" in said:
        sys.stderr.write("the example has no figure\n")
        return 1

    own = folder / "own"
    own.mkdir()
    left = LIMIT_SECONDS - (time.monotonic() - started)
    _run("git init -q .\n" + found["workflows"], own, left)
    for name in ("emissiongate-gate.yml", "emissiongate-publish.yml"):
        if "MohdJaved01/emissiongate@" not in (own / ".github/workflows" / name).read_text("utf-8"):
            sys.stderr.write(f"{name} is not the workflow\n")
            return 1
    sys.stdout.write(f"\nThe commands took {time.monotonic() - started:.0f} seconds.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
