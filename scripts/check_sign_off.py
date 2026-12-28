#!/usr/bin/env python3
r"""Has the author of every commit of a pull request signed it off (ADR-0058, CONTRIBUTING.md)?

    gh api --paginate --slurp repos/OWNER/REPO/pulls/N/commits > commits.json
    python -I scripts/check_sign_off.py commits.json --count 3 --head SHA \
      --opened-by LOGIN --owner OWNER

A sign-off is a line `Signed-off-by: Name <address>` at the end of the message, with the address of
the commit's author. Only the owner's own commits and Dependabot's need none, and only in a pull
request that they opened themselves: anybody can write somebody else's address into a commit, but
not open a pull request as them. For the same reason nobody but the owner can hand in a commit that
GitHub knows as somebody else's. An address that belongs to no account cannot be checked. Merge
commits count like others: they can hold any change. Standard library only.
Exit 0: all signed off. 1: some are not. 2: the input cannot be used.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEPENDABOT = "dependabot[bot]"
TRAILER = re.compile(r"^signed-off-by:[ \t]*(\S.*?)[ \t]*<([^<>\s]+)>[ \t]*$", re.I | re.M)


class Unusable(ValueError):
    pass


def signed_by(message: str) -> set[str]:
    """The addresses in the sign-offs of the last paragraph, where git puts them."""
    last = re.split(r"\n[ \t]*\n", message.replace("\r\n", "\n").strip())[-1]
    return {address.casefold() for _, address in TRAILER.findall(last)}


def problem(entry: dict, opened_by: str, owner: str) -> str | None:
    login = (entry.get("author") or {}).get("login")
    if login == opened_by and login in (owner, DEPENDABOT):
        return None
    if (entry.get("author") or {}).get("type") == "Bot":
        return "written by a program, which cannot sign off: a person has to take it over"
    if login not in (None, opened_by) and opened_by != owner:
        return "written by another account than the one that opened the pull request"
    signed = signed_by(entry["commit"]["message"])
    if entry["commit"]["author"]["email"].casefold() in signed:
        return None
    return "signed off with another address than the author's" if signed else "not signed off"


def check(doc: object, count: int, head: str, opened_by: str, owner: str) -> list[str]:
    """One line for each commit with something wrong, without anybody's address."""
    try:
        entries = [c for page in doc for c in page]  # type: ignore[attr-defined]
        if len(entries) != count or not entries:  # GitHub lists 250 commits at most
            raise Unusable(f"{len(entries)} commits listed, {count} expected")
        if entries[-1]["sha"] != head:  # pushed to since: the next run judges that
            raise Unusable("the list is not of the commit this run is for")
        found = [(str(e["sha"])[:12], problem(e, opened_by, owner)) for e in entries]
    except (KeyError, TypeError, AttributeError) as exc:
        raise Unusable(f"not a list of commits ({type(exc).__name__})") from None
    return [f"{sha}: {why}" for sha, why in found if why]


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("commits", type=Path)
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--opened-by", required=True)
    p.add_argument("--owner", required=True)
    a = p.parse_args()
    try:
        doc = json.loads(a.commits.read_text(encoding="utf-8"))
        bad = check(doc, a.count, a.head, a.opened_by, a.owner)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"cannot check the sign-offs: {exc}\n")
        return 2
    if bad:
        sys.stdout.write(
            "\n".join(bad) + "\n\nTo sign off the commits of your branch: git rebase --signoff "
            "main, then push with --force-with-lease.\nWhat a sign-off says: CONTRIBUTING.md\n"
        )
        return 1
    sys.stdout.write("Every commit that needs a sign-off has one.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
