#!/usr/bin/env python3
"""Judge what Grype found in the image (ADR-0055). Standard library only; run it with `python -I`.

    grype IMAGE -o json --file grype.json
    python -I scripts/check_vulnerabilities.py grype.json --distro debian --today 2026-12-28

A high or critical vulnerability with a fix fails, unless `.github/accepted-vulnerabilities.json`
accepts it, with a reason, until a date that has not passed. One without a fix is only listed:
there is nothing to update to. So is one that has a fix and no severity yet, and what Grype left out
by itself. A report that found nothing at all, or did not recognise the system, is not a pass.
Exit 0: nothing open. 1: something is. 2: an input cannot be used.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

ACCEPTED = Path(__file__).resolve().parent.parent / ".github" / "accepted-vulnerabilities.json"
JUDGED = ("Critical", "High")
KNOWN = (*JUDGED, "Medium", "Low", "Negligible", "Unknown")  # the worst first
# Days from `found` to `until`. "fix": our targets for a fix in SECURITY.md. "contained": it cannot
# do harm where the image runs, for the reason given, and the reason is looked at again.
LONGEST = {("fix", "Critical"): 7, ("fix", "High"): 30, ("contained", None): 90}
KEYS = {"id", "package", "severity", "status", "found", "until", "reason"}


class Unusable(ValueError):
    pass


def accepted(doc: object, today: date) -> dict[tuple[str, str], dict]:
    """The exceptions by (vulnerability, package). Anything unclear is refused, never skipped."""
    out: dict[tuple[str, str], dict] = {}
    if not isinstance(doc, dict) or not isinstance(doc.get("accepted"), list):
        raise Unusable("the exceptions are not {accepted: [...]}")
    for e in doc["accepted"]:
        if (
            not isinstance(e, dict)
            or set(e) != KEYS
            or not all(isinstance(v, str) for v in e.values())
        ):
            raise Unusable(f"an exception needs exactly these texts: {', '.join(sorted(KEYS))}")
        name = f"the exception for {e['id']}"
        try:
            found, until = date.fromisoformat(e["found"]), date.fromisoformat(e["until"])
        except ValueError:
            raise Unusable(f"{name}: a date is not YYYY-MM-DD") from None
        kind = (e["status"], e["severity"] if e["status"] == "fix" else None)
        if kind not in LONGEST or e["severity"] not in JUDGED:
            raise Unusable(f"{name}: status is fix or contained, severity Critical or High")
        if found > today:  # otherwise a year typed wrong is an exception for years
            raise Unusable(f"{name}: found is after today")
        if not 0 <= (until - found).days <= LONGEST[kind]:
            raise Unusable(f"{name}: at most {LONGEST[kind]} days from found to until")
        if len(e["reason"].split()) < 8:
            raise Unusable(f"{name}: say why, in a sentence")
        if (e["id"], e["package"]) in out:
            raise Unusable(f"{name} is there twice")
        out[e["id"], e["package"]] = e
    return out


def matches(doc: object, listed: str = "matches") -> list[dict]:
    """One entry for each vulnerability of a package, or `Unusable` for any other file. Grype can
    list one twice, from two sources or places: the worst severity counts, and any fix is a fix."""
    try:
        if doc["descriptor"]["name"] != "grype":  # type: ignore[index]
            raise Unusable("the report is not from grype")
        rows = {}
        for m in doc[listed]:  # type: ignore[index]
            v, a = m["vulnerability"], m["artifact"]
            if v["severity"] not in KNOWN:
                raise Unusable(f"{v['id']}: severity {v['severity']!r} is not known here")
            names = {v["id"], *(r["id"] for r in m.get("relatedVulnerabilities") or [])}
            where = sorted({x["path"] for x in a.get("locations") or []})
            row = rows.setdefault(
                (v["id"], a["name"], a["version"]),
                {
                    "id": v["id"],
                    "names": names,
                    "package": a["name"],
                    "version": a["version"],
                    "severity": v["severity"],
                    "fixed": False,
                    "versions": [],
                    "where": set(),
                },
            )
            row["severity"] = min(row["severity"], v["severity"], key=KNOWN.index)
            row["names"] |= names
            row["where"].update(where)
            if v["fix"]["state"] == "fixed":
                row["fixed"] = True
                row["versions"] += [x for x in v["fix"]["versions"] if x not in row["versions"]]
    except (KeyError, TypeError, AttributeError) as exc:
        raise Unusable(f"the report is not in a form this reads ({exc!r})") from None
    return [rows[k] for k in sorted(rows)]


def _line(m: dict) -> str:
    line = f"{m['severity']}: {m['id']} in {m['package']} {m['version']}"
    line += f" ({', '.join(sorted(m['where'])[:2])})" if m["where"] else ""
    return line + (f", fixed in {', '.join(m['versions'][:3]) or '?'}" if m["fixed"] else "")


def judge(
    found: list[dict], exceptions: dict, today: date
) -> tuple[list[str], list[str], list[str]]:
    """(open, accepted, waiting for a fix), as lines of text."""
    still_open, fine, waiting = [], [], []
    used = set()
    for m in found:
        if m["severity"] not in JUDGED:
            continue
        line = _line(m)
        if not m["fixed"]:
            waiting.append(line)
            continue
        key = next(
            ((n, m["package"]) for n in sorted(m["names"]) if (n, m["package"]) in exceptions), None
        )
        e = exceptions.get(key)
        used.add(key)
        if e is None:
            still_open.append(line)
        elif today > date.fromisoformat(e["until"]):
            still_open.append(f"{line}: accepted only until {e['until']}")
        elif m["severity"] == "Critical" and e["severity"] != "Critical":
            still_open.append(f"{line}: accepted as {e['severity']}, and is Critical now")
        else:
            fine.append(f"{line}. {e['status']}, until {e['until']}: {e['reason']}")
    fine += [
        f"No longer found, remove the exception: {k[0]} in {k[1]}"
        for k in sorted(set(exceptions) - used)
    ]
    return still_open, fine, waiting


def _load(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Unusable(f"{path.name}: {type(exc).__name__}") from None


def _inert(line: str) -> str:
    """The report quotes names from packages, and the summary is Markdown."""
    return re.sub(r"[^\w .,:;/()'+@~=-]", "?", line)[:400]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("report", type=Path)
    p.add_argument("--accepted", type=Path, default=ACCEPTED)
    p.add_argument("--distro", help="what the report must say the system is")
    p.add_argument("--today", type=date.fromisoformat, required=True)
    args = p.parse_args(argv)
    try:
        report = _load(args.report)
        found, left_out = matches(report), []
        if not found:
            raise Unusable("the report has no vulnerability at all, so the scan did not work")
        if args.distro and (report.get("distro") or {}).get("name") != args.distro:
            raise Unusable(f"the report is not of a {args.distro} system")
        if report.get("ignoredMatches"):
            left_out = matches(report, "ignoredMatches")
        exceptions = accepted(_load(args.accepted), args.today)
        still_open, fine, waiting = judge(found, exceptions, args.today)
    except Unusable as exc:
        sys.stderr.write(f"cannot judge: {exc}\n")
        return 2
    out = [f"{len(found)} known vulnerabilities in the image, of every severity."]
    for title, lines in (
        ("High or critical, with a fix, and open", still_open),
        ("Accepted for now", fine),
        ("High or critical, and nobody has a fix yet", waiting),
        (
            "With a fix, and no severity yet",
            [_line(m) for m in found if m["severity"] == "Unknown" and m["fixed"]],
        ),
        (
            "Left out by Grype itself, high or critical",
            [_line(m) for m in left_out if m["severity"] in JUDGED],
        ),
    ):
        out += ["", f"### {title}: {len(lines)}", "", *(f"- {_inert(x)}" for x in lines)]
    sys.stdout.write("\n".join(out) + "\n")
    return 1 if still_open else 0


if __name__ == "__main__":
    sys.exit(main())
