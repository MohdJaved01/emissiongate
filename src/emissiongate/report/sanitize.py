"""Untrusted text into Markdown (THREAT_MODEL B5). Rendering only; no numbers are made here.

Addresses, attribute values, OpenTofu errors, reasons and notes can come from a pull request. Before
they reach a comment they are collapsed to one line, capped, escaped for Markdown and HTML, and have
`@mentions`, autolinks and issue references broken with a zero-width space and `$` kept from
starting a formula, so they render as plain text and notify nobody. Code spans and fences are sized
to their content so they cannot close early.
"""

from __future__ import annotations

import re

from emissiongate.core.fleet import NODE_TYPE

ZWSP = "​"
ELLIPSIS = "…"
_MD = re.compile(r"([\\`*_{}\[\]()#+!|~])")
# Whatever stands before them: GitHub links `0https://x`, and `www.` after an underscore.
_SCHEME = re.compile(r":(?=//)")
_WWW = re.compile(r"(?i)www\.")
# GitHub links `GH-1` like `#1`, also when the `-` is escaped. GitLab has `GL-1`, and also links
# `!1`, `&1`, `~name`, `%name` and `^alert#1` (ADR-0072).
_ISSUE = re.compile(r"(?i)(?:#|G[HL]-|!|&(?:amp;)?)(?=\d)|[~%](?=[\w\"&])")
_FORMATS = {
    "instance_type": re.compile(NODE_TYPE),
    "region": re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d{1,2}"),
    "number": re.compile(r"\d{1,9}(?:\.\d{1,6})?"),
    "volume_type": re.compile(r"[a-z0-9]{2,12}"),
    # GitLab's can have dots and underscores, and are longer than GitHub's.
    "login": re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|[._-](?=[A-Za-z0-9])){0,254}"),
}
INVALID = "(invalid value)"
EMPTY = "(empty)"


def _one_line(value: object, limit: int) -> str:
    s = " ".join(str(value).split())
    return s if len(s) <= limit else s[: limit - 1] + ELLIPSIS


def _neutralise(s: str) -> str:
    s = s.replace("@", "@" + ZWSP)  # every one: `a@-b.example` becomes a mail link
    s = _SCHEME.sub(ZWSP + ":", s)
    s = _WWW.sub(lambda m: m.group(0)[:3] + ZWSP + ".", s)
    return _ISSUE.sub(lambda m: m.group(0) + ZWSP, s)


def text(value: object, limit: int = 300) -> str:
    """Plain prose: one line, capped, inert in Markdown and HTML."""
    s = _one_line(value, limit)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # Neither an escape nor an entity stops a formula. This is what GitHub documents.
    return _neutralise(_MD.sub(r"\\\1", s)).replace("$", "<span>$</span>")


def plain(value: object, limit: int = 300) -> str:
    """For a field shown as plain text (an annotation): one line, capped, printable characters only,
    with nothing that links or notifies."""
    return _neutralise("".join(c for c in _one_line(value, limit) if c.isprintable()))


def code(value: object, limit: int = 200) -> str:
    """An inline code span that its content cannot close; `|` escaped for table cells."""
    # Two backticks with nothing between them open a span that ends inside a later value.
    s = _one_line(value, limit).replace("|", "\\|") or EMPTY
    run = max((len(m) for m in re.findall(r"`+", s)), default=0)
    ticks = "`" * (run + 1)
    pad = " " if s.startswith("`") or s.endswith("`") else ""
    return f"{ticks}{pad}{s}{pad}{ticks}"


def fence(value: str, lang: str = "", limit: int = 20000) -> str:
    """A fenced code block longer than any backtick run inside it."""
    body = value if len(value) <= limit else value[:limit] + f"\n{ELLIPSIS} (truncated)\n"
    if not body.endswith("\n"):
        body += "\n"
    run = max((len(m) for m in re.findall(r"`+", body)), default=0)
    ticks = "`" * max(3, run + 1)
    return f"{ticks}{lang}\n{body}{ticks}"


def checked(kind: str, value: object) -> str:
    """`value` if it has the expected format for `kind`, else a fixed placeholder."""
    s = str(value)
    return s if _FORMATS[kind].fullmatch(s) else INVALID
