#!/usr/bin/env python3
"""Which pinned tools have a newer release (ADR-0055)? Standard library only; run with `python -I`.

Dependabot proposes updates of Python packages, actions and the base image. It cannot see a version
that stands in a script beside its SHA-256. This asks GitHub for the newest release of each, with
`gh`, and writes a list. It never changes a file: a person updates version and hash together.
Exit 0: all are the newest. 3: at least one is not. Anything else: it could not tell.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# repository on GitHub -> (file, how the version stands there)
PINNED = {
    "opentofu/opentofu": ("Dockerfile", r"opentofu/releases/download/v([\d.]+)/"),
    "opentofu/terraform-provider-aws": (
        "Dockerfile",
        r"terraform-provider-aws/releases/download/v([\d.]+)/",
    ),
    "sigstore/cosign": ("scripts/release_tools.sh", r"(?m)^cosign=([\d.]+)$"),
    "anchore/syft": ("scripts/release_tools.sh", r"(?m)^syft=([\d.]+)$"),
    "anchore/grype": ("scripts/scan_tools.sh", r"(?m)^grype=([\d.]+)$"),
    "gitleaks/gitleaks": ("scripts/scan_tools.sh", r"(?m)^gitleaks=([\d.]+)$"),
    "google/osv-scanner": ("scripts/scan_tools.sh", r"(?m)^osv_scanner=([\d.]+)$"),
    "rhysd/actionlint": (".github/workflows/ci.yml", r'ACTIONLINT_VERSION: "([\d.]+)"'),
}
VERSION = re.compile(r"v?(\d{1,6}(?:\.\d{1,6}){1,3})")


def pinned(root: Path = ROOT) -> dict[str, str]:
    out = {}
    for repo, (name, pattern) in PINNED.items():
        found = set(re.findall(pattern, (root / name).read_text(encoding="utf-8")))
        if len(found) != 1:
            raise ValueError(f"{name} names {len(found)} versions of {repo}")
        out[repo] = found.pop()
    return out


def newer(have: str, tag: str) -> str | None:
    """The version in `tag`, if it is newer than `have`."""
    match = VERSION.fullmatch(tag)
    if not match:
        raise ValueError(f"{tag[:40]!r} is not a version")
    parts = [tuple(int(x) for x in v.split(".")) for v in (have, match[1])]
    return match[1] if parts[1] > parts[0] else None


def _latest(repo: str) -> str:
    asked = subprocess.run(  # noqa: S603 no shell; `repo` is one of the names above
        ["gh", "api", f"repos/{repo}/releases/latest"],  # noqa: S607 the runner's own gh
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(asked.stdout)["tag_name"]


def main() -> int:
    old = []
    for repo, have in pinned().items():
        if new := newer(have, _latest(repo)):
            url = f"https://github.com/{repo}/releases/tag/v{new}"
            old.append(f"- **{repo}**: {have}, and [{new}]({url}) is out. In `{PINNED[repo][0]}`.")
    if not old:
        sys.stdout.write("Every pinned tool is the newest release.\n")
        return 0
    how = "Read what changed, then update version and SHA-256 together (docs/MAINTAINING.md)."
    sys.stdout.write("\n".join([*old, "", how, ""]))
    return 3


if __name__ == "__main__":
    sys.exit(main())
