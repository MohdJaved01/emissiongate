"""Where a resource is written, and which lines a pull request adds. For annotations only: nothing
here decides a figure or a verdict. Pure.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from emissiongate.contracts import SourceBlock
from emissiongate.core import hclparse

NATIVE = (".tf", ".tofu")
HUNK = re.compile(r"@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@")


def resource_blocks(files: Mapping[str, str | None]) -> dict[str, SourceBlock]:
    """The block of each `type.name` that is written exactly once in the tree. A name used in two
    directories could be either resource, so it has no block; nor has one in a file that does not
    parse, or in JSON syntax."""
    found: dict[str, list[SourceBlock]] = {}
    for path, text in files.items():
        if text is None or not path.endswith(NATIVE):
            continue
        try:
            items = hclparse.parse_native(text)
        except hclparse.HCLSyntaxError:
            continue
        for item in items:
            if item.name == "resource" and len(item.labels) == 2:
                block = SourceBlock(path=path, start=item.line, end=max(item.line, item.end))
                found.setdefault(".".join(item.labels), []).append(block)
    return {name: blocks[0] for name, blocks in found.items() if len(blocks) == 1}


def added_lines(patch: str | None) -> frozenset[int]:
    """Line numbers, in the new file, of the lines a unified diff adds."""
    out: set[int] = set()
    line = 0
    for text in (patch or "").split("\n"):
        hunk = HUNK.match(text)
        if hunk:
            line = int(hunk.group(1))
        elif line and text.startswith("+"):
            out.add(line)
            line += 1
        elif line and not text.startswith(("-", "\\")):
            line += 1
    return frozenset(out)


def first_added(
    blocks: Iterable[SourceBlock], added: Mapping[str, frozenset[int]]
) -> tuple[str, int] | None:
    """The first added line inside the first of `blocks` that has one."""
    for b in blocks:
        inside = [n for n in added.get(b.path, ()) if b.start <= n <= b.end]
        if inside:
            return b.path, min(inside)
    return None
