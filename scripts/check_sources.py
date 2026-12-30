"""Has a source of the vendored factors changed since we took it? (ADR-0044)

Compares files that something else downloaded with what this repository was made from, and writes a
short report in Markdown. It uses no network and changes no factor: a person does that, with a new
file, an ADR and the golden tests. The report has only our own words, numbers and file names.

    python scripts/check_sources.py --ccf DIR --ember CSV --egrid JSON \
        --today 2026-12-26 --out report.md

DIR has the files of Cloud Carbon Footprint's main branch under their own paths. A file that is gone
or has a new form is a finding too, because it also needs a person. Exit code: 0 nothing changed, 3
something did, 1 the comparison could not be made.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I` leaves it out

import extract_egrid
import extract_factors
import extract_grid

# Ember corrects old years by tiny amounts twice a month. Smaller changes than this wait.
WORTH_IT = 0.01


def ccf(source: Path) -> list[str]:
    """The files we extract from whose content is not the pinned one."""
    found = []
    for name, pinned in extract_factors.SHA256.items():
        path = source / name
        if not path.is_file():
            found.append(f"`{name}` is not there any more, or could not be downloaded")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != pinned:
            found.append(f"`{name}` is different")
    return found


def ember(data: bytes, vendored: dict, today: dt.date) -> list[str]:
    try:
        new = extract_grid.extract(data, today)["regions"]
    except (extract_grid.ExtractError, ValueError):
        return ["The file has another form than `scripts/extract_grid.py` knows"]
    found = []
    for region, old in vendored["regions"].items():
        now = new[region]
        change = now["g_per_kwh"] / old["g_per_kwh"] - 1
        if now["year"] != old["year"] or abs(change) >= WORTH_IT:
            found.append(
                f"{region}: {old['g_per_kwh']:.1f} g/kWh ({old['year']}) is now "
                f"{now['g_per_kwh']:.1f} ({now['year']}), {change:+.1%}"
            )
    return found


def egrid(data: bytes, vendored: dict) -> list[str]:
    """What a new edition of eGRID in EPA's Power Profiler changes. A new map alone does not."""
    try:
        new = extract_egrid.extract(data)["regions"]
    except extract_egrid.ExtractError:
        return ["The file has another form than `scripts/extract_egrid.py` knows, or is gone"]
    return [
        f"{region}: {old['lb_per_mwh']:.1f} lb/MWh ({old['year']}) is now "
        f"{new[region]['lb_per_mwh']:.1f} ({new[region]['year']})"
        for region, old in vendored["regions"].items()
        if (new[region]["lb_per_mwh"], new[region]["year"]) != (old["lb_per_mwh"], old["year"])
    ]


def report(ccf_found: list[str], ember_found: list[str], egrid_found: list[str]) -> str:
    since = f"{extract_factors.REPOSITORY}/compare/{extract_factors.COMMIT}...trunk"
    lines = ["A source of the vendored factors has changed. No factor in this repository has."]
    for title, found, how in (
        (
            f"Cloud Carbon Footprint, since `{extract_factors.COMMIT[:7]}`",
            ccf_found,
            f"[What changed]({since})",
        ),
        ("Ember, yearly electricity data", ember_found, f"[The file]({extract_grid.URL})"),
        (
            f"EPA's eGRID, in its Power Profiler since `{extract_egrid.COMMIT[:7]}`",
            egrid_found,
            f"[What changed]({extract_egrid.REPOSITORY}/compare/{extract_egrid.COMMIT}...master)",
        ),
    ):
        if found:
            lines += ["", f"**{title}**", "", *(f"- {x}" for x in found), "", how]
    lines += [
        "",
        "To take it over: `src/emissiongate/data/factors/README.md`. It needs a new file, an "
        "ADR, the golden tests and a methodology review. Close this issue if the change does not "
        "matter here.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare the factors' sources with ours")
    parser.add_argument("--ccf", type=Path, required=True)
    parser.add_argument("--ember", type=Path, required=True)
    parser.add_argument("--egrid", type=Path, required=True)
    parser.add_argument("--today", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        vendored = json.loads(extract_grid.OUTPUT.read_text(encoding="utf-8"))
        ours = json.loads(extract_egrid.OUTPUT.read_text(encoding="utf-8"))
        found = (
            ccf(args.ccf),
            ember(args.ember.read_bytes(), vendored, args.today),
            # A file that is gone is a finding, as in `ccf`.
            egrid(args.egrid.read_bytes() if args.egrid.is_file() else b"", ours),
        )
    except OSError as exc:
        sys.stderr.write(f"check_sources: {exc}\n")
        return 1
    if not any(found):
        sys.stdout.write("the sources are as we took them\n")
        return 0
    text = report(*found)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.write(text)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
