"""mkdocs hooks (ADR-0064). Our pages are written for GitHub; the site's Markdown reader wants some
things another way. This turns one into the other, so that nobody has to write a page twice.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
GITHUB = "https://github.com/MohdJaved01/emissiongate"
ITEM = re.compile(r"( *)([-*+]|\d{1,9}[.)])( +)(?=\S)")
FENCE = re.compile(r" *(`{3,}|~{3,})")
LINK = re.compile(r"(\]\()([^)\s]+)(\))")
ALERT = re.compile(r"> \[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$")
KINDS = {"IMPORTANT": "info", "CAUTION": "danger"}


def _alerts(lines: list[str]) -> list[str]:
    """GitHub's `> [!WARNING]` as the site's `!!! warning`."""
    out: list[str] = []
    inside = False
    for line in lines:
        if found := ALERT.match(line):
            out += ["!!! " + KINDS.get(found[1], found[1].lower()), ""]
            inside = True
        elif inside and line.startswith(">"):
            out.append(("    " + line[1:].removeprefix(" ")).rstrip())
        else:
            inside = False
            out.append(line)
    return out


def reflow(markdown: str) -> str:
    """Lists as Python-Markdown reads them: four spaces for each level, and an empty line
    before a list, a table or a block of code."""
    out: list[str] = []
    levels: list[int] = []  # for each open list, the column its text starts at
    fence = ""
    for line in markdown.split("\n"):
        text = line.lstrip(" ")
        indent = len(line) - len(text)
        if fence:
            base = levels[-1] if levels else 0
            out.append(" " * 4 * len(levels) + line[min(base, indent) :] if text else "")
            if re.fullmatch(rf"{fence[0]}{{{len(fence)},}}\s*", text):
                fence = ""
            continue
        if not text:
            out.append("")
            continue
        item = ITEM.match(line)
        opens = FENCE.match(line)
        follows = bool(out and out[-1])
        if item or opens or not follows or not levels or text.startswith("#"):
            while levels and indent < levels[-1]:
                levels.pop()
        deeper = " " * 4 * len(levels)
        rest = line[levels[-1] if levels and indent >= levels[-1] else indent :]
        if item:
            starts = not levels and follows and not ITEM.match(_first_of_block(out))
            out += ([""] if starts else []) + [deeper + rest.lstrip(" ")]
            levels.append(item.end())
            continue
        if follows and (opens or (text[0] == "|" and out[-1].lstrip()[0] != "|")):
            out.append("")
        if opens:
            fence = opens[1]
        out.append(deeper + rest)
    return "\n".join(_alerts(out))


def _first_of_block(out: list[str]) -> str:
    """The first line of the block that `out` ends with. An item after another item needs no empty
    line, but one after a paragraph or code inside an item does."""
    first = ""
    for line in reversed(out):
        if not line:
            break
        first = line
    return first


def links(markdown: str, page: str, on_site: set[str]) -> str:
    """Links to files that the site does not have lead to GitHub. `page` is relative to docs/."""
    here = posixpath.dirname(posixpath.join("docs", page))

    def one(m: re.Match[str]) -> str:
        target, _, anchor = m[2].partition("#")
        if not target or re.match(r"[a-z][a-z+.-]*:", target):
            return m[0]
        path = posixpath.normpath(posixpath.join(here, target))
        if path.startswith("docs/") and path.removeprefix("docs/") in on_site:
            return m[0]
        file = ROOT / path
        if not file.exists():
            raise ValueError(f"{page}: {m[2]} leads nowhere")
        if (file / "README.md").is_file() and f"{path}/README.md".removeprefix("docs/") in on_site:
            return f"{m[1]}{target.rstrip('/')}/README.md{'#' + anchor if anchor else ''}{m[3]}"
        kind = "tree" if file.is_dir() else "blob"
        return f"{m[1]}{GITHUB}/{kind}/main/{path}{'#' + anchor if anchor else ''}{m[3]}"

    out, fence = [], ""
    for line in markdown.split("\n"):
        found = FENCE.match(line)
        if found and not fence:
            fence = found[1]
        elif found and found[1].startswith(fence) and not line.strip().strip(fence[0]):
            fence = ""
        elif not fence:
            line = _around_code(line, one)
        out.append(line)
    return "\n".join(out)


def _around_code(line: str, one: Any) -> str:
    """What looks like a link inside `code` stays. Code as the text of a link does not matter."""
    kept: list[str] = []

    def hide(m: re.Match[str]) -> str:
        kept.append(m[0])
        return f"\0{len(kept) - 1}\0"

    line = LINK.sub(one, re.sub(r"`+[^`]+`+", hide, line))
    return re.sub(r"\0(\d+)\0", lambda m: kept[int(m[1])], line)


def on_page_markdown(markdown: str, *, page: Any, config: Any, files: Any) -> str:
    on_site = {f.src_uri for f in files if not f.inclusion.is_excluded()}
    return reflow(links(markdown, page.file.src_uri, on_site))
