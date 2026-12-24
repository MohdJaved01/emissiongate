"""Where a resource is written and used, and which lines a pull request adds. For annotations, and
for what a suggestion may edit: nothing here decides a figure or a verdict. Pure.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace

from emissiongate.contracts import SourceBlock
from emissiongate.core import hclparse
from emissiongate.core.planjson import Config, Side, is_region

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
        # Every directory with configuration could be read, so none fits without being seen.
        self.whole = all(
            posixpath.dirname(f) in self.declared for f in files if f.endswith((*NATIVE, *JSON))
        )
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


def file_of(files: Mapping[str, str | None], name: str) -> str | None:
    """The file of the top directory that has the one block `type.name`; None if there is none, if
    there is more than one (an override file), or if it is JSON or not certain."""
    found = []
    for path, text in sorted(files.items()):
        if "/" in path or not path.endswith((*NATIVE, *JSON)):
            continue
        parse = hclparse.parse_json if path.endswith(JSON) else hclparse.parse_native
        try:
            items = parse(text) if text is not None else None
        except hclparse.HCLSyntaxError:
            items = None
        if items is None:
            return None
        found += [path for i in items if i.name == "resource" and ".".join(i.labels) == name]
    return found[0] if len(found) == 1 and found[0].endswith(NATIVE) else None


def declares(files: Mapping[str, str | None], config: Config | None, root: str) -> bool:
    """Whether the code in `root` has everything that the plan's root module has."""
    there = _declared(files).get(root)
    return config is not None and there is not None and config.declares(()) <= set(there)


def _variable(tokens: tuple[hclparse.Token, ...]) -> str | None:
    """`x` for an expression that is `var.x` or `"${var.x}"` and nothing else."""
    toks = [t for t in tokens if t.kind != "newline"]
    if len(toks) == 1 and toks[0].kind == "template" and len(toks[0].parts) == 1:
        return _variable(toks[0].parts[0].tokens)
    if [(t.kind, t.value) for t in toks[:2]] != [("ident", "var"), ("op", ".")]:
        return None
    return toks[2].value if len(toks) == 3 and toks[2].kind == "ident" else None


def regions(files: Mapping[str, str | None], config: Config, root: str) -> dict[str, str]:
    """Region by provider (`aws`, `aws.us`), for those whose region is a variable of the plan.

    A plan lists the variables a region refers to, not what is done with them, so every provider
    block in the planned directory is read. If one cannot be, or two differ, nothing is known.
    """
    found: dict[str, set[str | None]] = {}
    for path, text in files.items():
        if posixpath.dirname(path) != root or not path.endswith((*NATIVE, *JSON)):
            continue
        parse = hclparse.parse_json if path.endswith(JSON) else hclparse.parse_native
        try:
            items = parse(text) if text is not None else None
        except hclparse.HCLSyntaxError:
            items = None
        if items is None:
            return {}
        for item in items:
            if item.name != "provider" or not item.labels:
                continue
            body = {sub.name: sub.expr for sub in item.body or ()}
            alias = hclparse.literal(body["alias"]) if "alias" in body else ""
            if alias is None:
                return {}
            key = ".".join(filter(None, (item.labels[0], alias)))
            if "region" in body:
                found.setdefault(key, set()).add(_variable(body["region"]))
    out = {}
    for key, names in found.items():
        name = next(iter(names)) if len(names) == 1 else None
        value = config.variables.get(name) if name else None
        if is_region(value):
            out[key] = value
    return out


def with_regions(side: Side, files: Mapping[str, str | None], root: str | None) -> Side:
    """`side` with the provider regions that the code of the same commit confirms. `root` is the
    planned directory; None finds it, as `Sources` does."""
    if side.config is None or not files:
        return side
    sources = Sources(files, side.config, root)
    where = sources.root
    if where is None or (root is None and not sources.whole):  # a figure depends on it
        return side
    known = regions(files, side.config, where)
    return replace(side, config=replace(side.config, regions=known))


TEMPLATE = "aws_launch_template"
# What names a template, in a block or an argument called `launch_template…`.
NAMING = {"id", "name", "launch_template_id", "launch_template_name"}


def _templates(tokens: tuple[hclparse.Token, ...]) -> set[str]:
    """Names of the launch templates an expression refers to. "" for one that cannot be told, such
    as a data source's."""
    toks = [t for t in tokens if t.kind != "newline"]
    out = {n for t in toks for p in t.parts for n in _templates(p.tokens)}
    for i, tok in enumerate(toks):
        if (tok.kind, tok.value) == ("ident", TEMPLATE):
            after = toks[i + 1 : i + 3]
            named = len(after) == 2 and after[0].value == "." and after[1].kind == "ident"
            data = [t.value for t in toks[max(i - 2, 0) : i]] == ["data", "."]
            out.add(after[1].value if named and not data else "")
    return out


def _reference(tokens: tuple[hclparse.Token, ...]) -> bool:
    """Whether an expression is one plain reference, `a.b[0].id` or `"${a.b.id}"`."""
    toks = [t for t in tokens if t.kind != "newline" and t.value != ","]
    if len(toks) == 1 and toks[0].kind == "template" and len(toks[0].parts) == 1:
        return _reference(toks[0].parts[0].tokens)
    return (
        bool(toks)
        and toks[0].kind == "ident"
        and all(
            t.kind in ("ident", "number", "template") or t.value in (".", "[", "]") for t in toks
        )
    )


def _texts(tokens: tuple[hclparse.Token, ...]) -> set[str]:
    parts = [p for t in tokens for p in t.parts]
    return {p.text for p in parts if p.text} | {x for p in parts for x in _texts(p.tokens)}


def _same(tokens: tuple[hclparse.Token, ...]) -> tuple:
    """An expression without its line numbers, to compare with another."""
    toks = [t for t in tokens if t.kind != "newline" and t.value != ","]
    return tuple((t.kind, t.value, tuple((p.text, _same(p.tokens)) for p in t.parts)) for t in toks)


def _uses(item: hclparse.Item, inside: bool = False) -> set[str]:
    """Launch templates an item uses, "" for one that is named in a way that cannot be told."""
    label = item.labels[0] if item.name == "dynamic" and item.labels else item.name
    takes = label.startswith("launch_template")
    out = _templates(item.expr)
    if item.body is not None:
        for sub in item.body:
            out |= _uses(sub, inside or takes)
    elif item.name.startswith("launch_template_") or (inside and item.name in NAMING):
        out |= set() if out and _reference(item.expr) else {""}
    elif takes and not out:
        out = {""}
    return out


def template_users(files: Mapping[str, str | None], name: str) -> set[str] | None:
    """The root module's items that use the launch template `name` or may do so, for example
    `resource.aws_autoscaling_group.web`. None if a file cannot be read."""
    out: set[str] = set()
    found: list[hclparse.Item] = []
    for path, text in files.items():
        if posixpath.dirname(path) or not path.endswith((*NATIVE, *JSON)):
            continue
        parse = hclparse.parse_json if path.endswith(JSON) else hclparse.parse_native
        try:
            items = parse(text) if text is not None else None
        except hclparse.HCLSyntaxError:
            items = None
        if items is None:
            return None
        found += items
    names = [
        sub.expr
        for item in found
        if (item.name, item.labels) == ("resource", (TEMPLATE, name))
        for sub in item.body or ()
        if sub.name == "name"
    ]
    # its name in AWS, which a module may be given instead of a reference
    called = {text for e in names if (text := hclparse.literal(e))}
    for item in found:
        used = _uses(item)
        if item.name == "resource" and item.labels[:1] == (TEMPLATE,):
            used -= {"", item.labels[-1]}  # its own arguments name no other template
        if item.name == "module":
            given = [sub.expr for sub in item.body or ()]
            texts = {x for expr in given for x in _texts(expr)}
            computed = {_same(e) for e in given} & {_same(e) for e in names}
            if computed or texts & called or any(x.startswith("lt-") for x in texts):
                used |= {""}
        if used & {name, ""}:
            out.add(".".join((item.name, *item.labels)))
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
