"""Extract a second published grid intensity for each AWS region from Ember's open data (ADR-0042).

Reads the yearly CSV that a human downloaded and writes the JSON that `core/factors.py` loads beside
the Cloud Carbon Footprint factors. It uses no network. It never replaces a factor: the engine uses
these values only to say how far two published figures are apart.

    python scripts/extract_grid.py CSV --retrieved 2026-12-26            # writes the file
    python scripts/extract_grid.py CSV --retrieved 2026-12-26 --check    # compares it
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FACTORS = ROOT / "src" / "emissiongate" / "data" / "factors"
OUTPUT = FACTORS / "ember_grid.json"
URL = (
    "https://files.ember-energy.org/public-downloads/generation/outputs/"
    "release_generation_yearly_global.csv"
)
# The country an AWS region is in (AWS's own region names). Ember has one figure for a country.
COUNTRY = {
    "af-south-1": "ZAF",
    "ap-east-1": "HKG",
    "ap-east-2": "TWN",
    "ap-northeast-1": "JPN",
    "ap-northeast-2": "KOR",
    "ap-northeast-3": "JPN",
    "ap-south-1": "IND",
    "ap-south-2": "IND",
    "ap-southeast-1": "SGP",
    "ap-southeast-2": "AUS",
    "ap-southeast-3": "IDN",
    "ap-southeast-4": "AUS",
    "ap-southeast-5": "MYS",
    "ap-southeast-6": "NZL",
    "ap-southeast-7": "THA",
    "ca-central-1": "CAN",
    "ca-west-1": "CAN",
    "cn-north-1": "CHN",
    "cn-northwest-1": "CHN",
    "eu-central-1": "DEU",
    "eu-central-2": "CHE",
    "eu-north-1": "SWE",
    "eu-south-1": "ITA",
    "eu-south-2": "ESP",
    "eu-west-1": "IRL",
    "eu-west-2": "GBR",
    "eu-west-3": "FRA",
    "il-central-1": "ISR",
    "me-central-1": "ARE",
    "me-south-1": "BHR",
    "mx-central-1": "MEX",
    "sa-east-1": "BRA",
}
WITHOUT = "CCF has a figure for part of the country, Ember one for all of it: not comparable"
EXCLUDED = ("us-east-1", "us-east-2", "us-west-1", "us-west-2", "us-gov-east-1", "us-gov-west-1")
INTENSITY = "Emissions intensity (gCO2e/kWh)"


class ExtractError(Exception):
    """The file is not in the form this script knows."""


def extract(data: bytes, retrieved: dt.date) -> dict:
    rows = csv.DictReader(data.decode("utf-8-sig").splitlines())
    needed = {"Area", "ISO 3 code", "Year", "Electricity source", INTENSITY}
    if missing := needed - set(rows.fieldnames or ()):
        raise ExtractError(f"no column {sorted(missing)}")
    wanted = set(COUNTRY.values())
    latest: dict[str, tuple[int, str, float]] = {}
    seen: set[tuple[str, int]] = set()
    for row in rows:
        iso = row["ISO 3 code"]
        if iso not in wanted or row["Electricity source"] != "Total generation":
            continue
        if not row[INTENSITY]:
            continue
        year, value = int(row["Year"]), float(row[INTENSITY])
        if (iso, year) in seen:
            raise ExtractError(f"{iso} has two figures for {year}")
        seen.add((iso, year))
        if not (math.isfinite(value) and 0 < value < 2000) or year > retrieved.year:
            raise ExtractError(f"{iso} {year}: {value} is not a grid intensity")
        if iso not in latest or year > latest[iso][0]:
            latest[iso] = (year, row["Area"], value)
    if missing := wanted - set(latest):
        raise ExtractError(f"no figure for {sorted(missing)}")
    return {
        "_provenance": {
            "source": "Ember, Yearly Electricity Data",
            "url": URL,
            "licence": "CC BY 4.0",
            "retrieved": retrieved.isoformat(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "extracted_by": "scripts/extract_grid.py, not hand-typed; see factors/README.md",
            "synthetic": False,
        },
        "regions": {
            region: {
                "g_per_kwh": latest[iso][2],
                "year": latest[iso][0],
                "area": latest[iso][1],
            }
            for region, iso in sorted(COUNTRY.items())
        },
        "excluded_regions": dict.fromkeys(EXCLUDED, WITHOUT),
        "_notes": [
            "The latest full year that Ember has for the country, all generation in it.",
            "Ember counts emissions over the life cycle of each source. CCF's figures are, as far "
            "as we can tell, of power stations only. So part of the difference is one of method.",
        ],
    }


def render(doc: dict) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract grid intensities from Ember's CSV")
    parser.add_argument("csv", type=Path, help="the downloaded file")
    parser.add_argument("--retrieved", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--check", action="store_true", help="compare, write nothing")
    args = parser.parse_args(argv)
    try:
        text = render(extract(args.csv.read_bytes(), args.retrieved))
    except (ExtractError, OSError, ValueError) as exc:
        sys.stderr.write(f"extract_grid: {exc}\n")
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
