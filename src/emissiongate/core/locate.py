"""Where a resource is written and used, and which lines a pull request adds. For annotations, and
for what a suggestion may edit: nothing here decides a figure or a verdict. Pure.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping

from emissiongate.contracts import SourceBlock
from emissiongate.core import hclparse
from emissiongate.core.planjson import Config

NATIVE = (".tf", ".tofu")
JSON = (".tf.json", ".tofu.json")
HUNK = re.compile(r"@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@")

Part = tuple[str, str]  # (address of the module, "" for the root; `type.name`)


def _declared(files: Mapping[str, str | None]) -> dict[str, dict[str, list[SourceBlock]]]:
    """Blocks by directory and name: `type.name`, or `module.name` for a module call. A directory
    with a file that does not parse, or in JSON syntax, is left out: it could declare anything."""
    out: dict[str, dict[str, list[SourceBlock]]] = {}
    unread: set[str] = set()
    for path, text in files.items():
        folder = posixpath.dirname(path)
        if path.endswith(JSON):
            unread.add(folder)
        if not path.endswith(NATIVE):
            continue
        names = out.setdefault(folder, {})
        try:
            items = hclparse.parse_native(text) if text is not None else None
        except hclparse.HCLSyntaxError:
            items = None
        if items is None:
            unread.add(folder)
            continue
        for item in items:
            if (item.name, len(item.labels)) in (("resource", 2), ("module", 1)):
                name = ".".join(
                    item.labels if item.name == "resource" else ("module", *item.labels)
                )
                block = SourceBlock(path=path, start=item.line, end=max(item.line, item.end))
                names.setdefault(name, []).append(block)
    return {folder: names for folder, names in out.items() if folder not in unread}


class Sources:
    """The files of a pull request, read next to the configuration in its plan."""

    def __init__(
        self, files: Mapping[str, str | None], config: Config | None, root: str | None = None
    ) -> None:
        """`root` is the directory that was planned. Without it, that is the only directory which
        declares everything the plan's root module has; if two do, nothing can be located."""
        self.config = config
        self.declared = _declared(files)
        self.root = root
        if root is None and config is not None:
            wanted = config.declares(())
            fits = [d for d, names in self.declared.items() if wanted and wanted <= set(names)]
            self.root = fits[0] if len(fits) == 1 else None

    def block(self, part: Part) -> SourceBlock | None:
        """The one block that declares a resource; None if it is not certain which that is."""
        module, name = part
        if self.config is None or self.root is None:
            return None
        folder = self.config.directory(module, self.root)
        found = self.declared.get(folder, {}).get(name, []) if folder is not None else []
        return found[0] if len(found) == 1 else None


def users(files: Mapping[str, str | None], resource: str) -> set[str] | None:
    """The root module's blocks that mention `type.name`, as `resource.type.name`, `output.x` and so
    on. None if that is not certain. A mention in a comment counts too."""
    mention = re.compile(rf"(?<![\w.-]){re.escape(resource)}(?![\w-])")
    out: set[str] = set()
    for path, text in files.items():
        if posixpath.dirname(path) or not path.endswith((*NATIVE, *JSON)):
            continue
        if text is None:
            return None
        if not mention.search(text):
            continue
        try:
            items = [] if path.endswith(JSON) else hclparse.parse_native(text)
        except hclparse.HCLSyntaxError:
            return None
        lines, found = text.split("\n"), 0
        for item in items:
            body = "\n".join(lines[item.line - 1 : max(item.line, item.end)])
            if mention.search(body):
                found += len(mention.findall(body))
                out.add(".".join((item.name, *item.labels)))
        if found != len(mention.findall(text)):  # outside every block: not understood
            return None
    return out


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
