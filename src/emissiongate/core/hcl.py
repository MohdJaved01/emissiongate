"""Minimal HCL writing and editing.

What is written is `tofu fmt`-clean by construction: consecutive attributes in a block align their
`=`, and a nested block or a blank line starts a new alignment group. An edit replaces the value of
one argument that is there, at the place where `core/hclparse.py` read it, and leaves the rest of
the file alone (ADR-0040). Free-form HCL is never accepted.
"""

from __future__ import annotations

import bisect
import json
import re
from dataclasses import dataclass, field

from emissiongate.core import hclparse as hp

INDENT = "  "


@dataclass(frozen=True)
class Attr:
    key: str
    value: str  # raw HCL expression, e.g. '"g5.2xlarge"', 'var.ami_arm64', '4'


@dataclass(frozen=True)
class Block:
    kind: str
    labels: tuple[str, ...] = ()
    body: tuple[Attr | Block | None, ...] = field(default_factory=tuple)  # None = blank line


def q(value: str) -> str:
    """Quote a string literal for HCL."""
    return json.dumps(value)


def qlist(values: list[str]) -> str:
    return "[" + ", ".join(q(v) for v in values) + "]"


def render(block: Block, depth: int = 0) -> str:
    pad = INDENT * depth
    head = " ".join([block.kind, *(q(label) for label in block.labels)])
    if not block.body:
        return f"{pad}{head} {{}}"
    lines = [f"{pad}{head} {{"]
    group: list[Attr] = []

    def flush() -> None:
        if not group:
            return
        width = max(len(a.key) for a in group)
        for a in group:
            lines.append(f"{pad}{INDENT}{a.key.ljust(width)} = {a.value}")
        group.clear()

    for item in block.body:
        if isinstance(item, Attr):
            group.append(item)
        elif item is None:
            flush()
            lines.append("")
        else:
            flush()
            lines.append(render(item, depth + 1))
    flush()
    lines.append(f"{pad}}}")
    return "\n".join(lines)


def render_file(blocks: list[Block], header: str | None = None) -> str:
    parts = [header.rstrip("\n")] if header else []
    parts.extend(render(b) for b in blocks)
    return "\n\n".join(parts) + "\n"


# ---- editing (ADR-0040) ------------------------------------------------------------------------


def _resource(text: str, kind: str, labels: tuple[str, ...]) -> hp.Item:
    found = [i for i in hp.parse_native(text) if (i.name, i.labels) == (kind, labels)]
    if len(found) != 1:
        what = "not found" if not found else "written more than once"
        raise KeyError(f"block {kind} {labels} {what}")
    return found[0]


def _argument(text: str, kind: str, labels: tuple[str, ...], key: str) -> hp.Item | None:
    body = _resource(text, kind, labels).body or ()
    found = [i for i in body if i.name == key and i.body is None]
    if len(found) > 1:
        raise KeyError(f"attribute {key} is given twice in {kind} {labels}")
    return found[0] if found else None


def _plain(expr: tuple[hp.Token, ...]) -> bool:
    """Whether a value can be replaced without losing logic: a string, number or word, or a plain
    reference such as `var.type`. Not `var.big ? "a" : "b"`, a call or a string with `${...}`."""
    if hp.literal(expr) is not None:
        return expr[0].value != "<<"
    if len(expr) == 1:
        return expr[0].kind in ("number", "ident")
    names, dots = expr[::2], expr[1::2]
    return (
        len(expr) % 2 == 1
        and all(t.kind == "ident" for t in names)
        and all(t.value == "." for t in dots)
    )


def get_attribute(text: str, kind: str, labels: tuple[str, ...], key: str) -> str | None:
    """The value of an argument of one block, as it is written; None if it has none."""
    item = _argument(text, kind, labels, key)
    if item is None:
        return None
    return text.replace("\r\n", "\n")[item.expr[0].start : item.expr[-1].end]


def set_attribute(text: str, kind: str, labels: tuple[str, ...], key: str, value: str) -> str:
    """Replace the value of an argument of one block. Every other character stays as it is, except
    the spaces before a comment on that line, which keep the comment in its column."""
    item = _argument(text, kind, labels, key)
    if item is None:
        raise KeyError(f"attribute {key} not found in {kind} {labels}")
    if not _plain(item.expr):
        raise ValueError(f"{key} of {'.'.join(labels)} is computed, so it is not replaced")
    crlf = [m.start() for m in re.finditer("\r\n", text)]
    crlf = [at - n for n, at in enumerate(crlf)]  # where the reader sees each of them
    start, end = (
        at + bisect.bisect_left(crlf, at) for at in (item.expr[0].start, item.expr[-1].end)
    )
    rest = text[end:]
    gap = len(rest) - len(rest.lstrip(" "))
    if gap and rest[gap:].startswith(("#", "//")) and _comment_beside(text, start):
        rest = " " * max(1, gap + (end - start) - len(value)) + rest[gap:]
    return text[:start] + value + rest


def _comment_beside(text: str, at: int) -> bool:
    """Whether the line above or below has a comment after its code: `tofu fmt` aligns those."""
    lines = text.splitlines()
    here = text.count("\n", 0, at)
    around = [lines[n] for n in (here - 1, here + 1) if 0 <= n < len(lines)]
    return any(re.search(r"=.*\S\s+(#|//)", line) for line in around)


def append_blocks(text: str, blocks: list[str]) -> str:
    """The file with blocks added at its end after a blank line, with the line endings it has."""
    lines = text.replace("\r\n", "\n")
    gap = "" if not lines or lines.endswith("\n\n") else "\n" if lines.endswith("\n") else "\n\n"
    added = gap + "\n\n".join(blocks) + "\n"
    return text + (added.replace("\n", "\r\n") if "\r\n" in text else added)


def block_names(text: str, kind: str, resource_type: str | None = None) -> list[tuple[str, ...]]:
    """Labels of every top-level block of a kind (optionally one resource type)."""
    return [
        i.labels
        for i in hp.parse_native(text)
        if i.name == kind and (resource_type is None or i.labels[:1] == (resource_type,))
    ]
