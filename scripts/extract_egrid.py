"""Extract the grid intensity of the subregions of AWS's US regions from EPA's eGRID (ADR-0074).

Reads `app/data/subregion.json` of EPA's Power Profiler, which has eGRID's rates for each part of
the US grid, and writes the JSON that `core/factors.py` loads beside the Cloud Carbon Footprint
factors. It uses no network. Like Ember's (`extract_grid.py`), these values never replace a factor:
they only say how far two published figures are apart. Cloud Carbon Footprint's US factors are of
the same edition, for the larger NERC regions.

    python scripts/extract_egrid.py subregion.json            # writes the file
    python scripts/extract_egrid.py subregion.json --check    # compares it
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "src" / "emissiongate" / "data" / "factors" / "egrid_grid.json"
REPOSITORY = "https://github.com/USEPA/power-profiler"
COMMIT = "f42a47a958325f134a11e609eaa6612893ad3140"
FILE = "app/data/subregion.json"
SHA256 = "6c0b92689d809b30753e608424a63b054b9956e1a6f1e342c812de8805b4f675"
# The part of the grid an AWS region is in: AWS names the state, EPA's table of zip codes the part.
# ADR-0074 says how clear that is for each.
SUBREGION = {
    "us-east-1": "SRVC",  # N. Virginia
    "us-east-2": "RFCW",  # Ohio
    "us-west-1": "CAMX",  # N. California
    "us-west-2": "NWPP",  # Oregon
}
WITHOUT = "AWS does not say in which state this region is, so its part of the grid is not known"
EXCLUDED = ("us-gov-east-1", "us-gov-west-1")
UNIT = "lb/MWh"
KG_PER_LB = 0.45359237  # exact, by the definition of the pound; kg/MWh is g/kWh


class ExtractError(Exception):
    """The file is not in the form this script knows."""


def extract(data: bytes) -> dict:
    try:
        parts = [f["properties"] for f in json.loads(data)["features"]]
        wanted = [p for p in parts if p.get("name") in SUBREGION.values()]
        rates = {
            p["name"]: (p["emissionFactor"]["co2eEmissionRate"], p["dataYear"], p["fullName"])
            for p in wanted
        }
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ExtractError("not the file of the Power Profiler") from exc
    if len(wanted) != len(rates):
        raise ExtractError("a part of the grid is there twice")
    if missing := set(SUBREGION.values()) - set(rates):
        raise ExtractError(f"no figure for {sorted(missing)}")
    regions = {}
    for region, name in sorted(SUBREGION.items()):
        rate, year, full = rates[name]
        if not isinstance(rate, dict) or rate.get("units") != UNIT:
            raise ExtractError(f"{name}: the rate is not in {UNIT}")
        value = rate.get("value")
        if type(value) not in (int, float) or not (math.isfinite(value) and 0 < value < 4000):
            raise ExtractError(f"{name}: not a rate")
        if type(year) is not int or not 2000 < year < 2100 or not isinstance(full, str):
            raise ExtractError(f"{name}: no year or name")
        regions[region] = {
            "g_per_kwh": value * KG_PER_LB,
            "lb_per_mwh": value,
            "year": year,
            "area": f"{name}, {full}",
        }
    if len({r["year"] for r in regions.values()}) != 1:
        raise ExtractError("the parts of the grid are not of one year")
    return {
        "_provenance": {
            "source": "US EPA, eGRID2023 revision 2 (12 June 2025), as in EPA's Power Profiler",
            "repository": REPOSITORY,
            "commit": COMMIT,
            "file": FILE,
            "sha256": hashlib.sha256(data).hexdigest(),
            "licence": "MIT",
            "extracted_by": "scripts/extract_egrid.py, not hand-typed; see factors/README.md",
            "synthetic": False,
        },
        "regions": regions,
        "excluded_regions": dict.fromkeys(EXCLUDED, WITHOUT),
        "_notes": [
            "CO2e total output emission rate of the eGRID subregion: what its power stations emit, "
            "divided by what they generate.",
            f"g_per_kwh is lb_per_mwh x {KG_PER_LB}.",
        ],
    }


def render(doc: dict) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract US grid intensities from EPA's file")
    parser.add_argument("json", type=Path, help="the downloaded file")
    parser.add_argument("--check", action="store_true", help="compare, write nothing")
    args = parser.parse_args(argv)
    try:
        data = args.json.read_bytes()
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise ExtractError(f"not the file of commit {COMMIT[:7]}: its SHA-256 is another one")
        text = render(extract(data))
    except (ExtractError, OSError) as exc:
        sys.stderr.write(f"extract_egrid: {exc}\n")
        return 1
    if args.check:
        same = OUTPUT.exists() and OUTPUT.read_text(encoding="utf-8") == text
        sys.stdout.write(f"{OUTPUT.name}: {'unchanged' if same else 'DIFFERENT'}\n")
        return 0 if same else 1
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.write(f"wrote {OUTPUT}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
