"""Make the example repositories from examples/repositories (ADR-0064).

    python scripts/build_example_repos.py OUT_DIR

Each becomes OUT_DIR/<name>/ with the default branch's files, and OUT_DIR/<name>.pull-request/ with
those that its open pull request changes. The workflows are those of examples/workflows, unless an
example has its own, so a release changes them in one place. It writes files and nothing else: a
maintainer publishes them (docs/MAINTAINING.md).
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE, WORKFLOWS = ROOT / "examples" / "repositories", ROOT / "examples" / "workflows"
SHARED = ("emissiongate-gate.yml", "emissiongate-publish.yml")
OWN = re.compile(r"data-origin: customer.*")
OURS = "data-origin: synthetic # `customer` in your repository"


def names() -> list[str]:
    return sorted(p.name for p in SOURCE.iterdir() if p.is_dir())


def build(name: str, out: Path) -> Path:
    """The files of one example, in `out/name`, which must not exist."""
    target = out / name
    shutil.copytree(SOURCE / name / "repository", target)
    shutil.copy2(ROOT / "LICENSE", target / "LICENSE")
    folder = target / ".github" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    for file in SHARED:
        if (folder / file).exists():
            continue
        text = (WORKFLOWS / file).read_text(encoding="utf-8")
        text, found = OWN.subn(OURS, text)
        if found != 1:
            raise SystemExit(f"{file}: expected data-origin once")
        (folder / file).write_text(text, encoding="utf-8", newline="\n")
    shutil.copytree(SOURCE / name / "pull-request", out / f"{name}.pull-request")
    return target


def main() -> int:
    if len(sys.argv) != 2:
        sys.stderr.write(f"usage: {sys.argv[0]} OUT_DIR\n")
        return 2
    for name in names():
        build(name, Path(sys.argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
