"""Which root modules a repository has, and which of them a pull request changes (GATE §3c). Pure.

A project is a directory that is planned on its own. The repository's configuration can list them.
Otherwise they are found: a directory with a provider, a backend or a cloud block that no other
directory calls as a module, and the top directory if it has any configuration.

Files are read by `core/hclparse.py`. One that does not parse makes its directory a project, so that
the gate says it cannot be read instead of leaving it out.
"""

from __future__ import annotations

import posixpath
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from emissiongate.core import hclparse
from emissiongate.core.safety import CONFIG, is_var_file, loaded_by_tofu

TERRAGRUNT = ("terragrunt.hcl", "terragrunt.stack.hcl")

Files = Mapping[str, str | None]  # text by posix path from the top; None if it is not text


@dataclass(frozen=True)
class Project:
    dir: str = ""  # from the top of the repository; "" is the top
    name: str = ""  # "" only for a project that is the whole result
    workspace: str | None = None
    var_files: tuple[str, ...] = ()  # from the top of the repository

    @property
    def plain(self) -> bool:
        return not self.dir and self.workspace is None and not self.var_files

    @property
    def stem(self) -> str:
        """The name of its plan file, without `.json`: a file name cannot have a `/`."""
        return self.name.replace("/", "-")


@dataclass
class Folder:
    root: bool = False  # it configures a provider or a backend, or it cannot be read
    calls: set[str] = field(default_factory=set)  # directories it calls as modules
    unread: bool = False


def folders(files: Files) -> dict[str, Folder]:
    """The directories with configuration in them."""
    out: dict[str, Folder] = {}
    for path in sorted(files):
        if not path.endswith(CONFIG):
            continue
        here = posixpath.dirname(path)
        folder = out.setdefault(here, Folder())
        text = files[path]
        parse = hclparse.parse_json if path.endswith(".json") else hclparse.parse_native
        try:
            items = parse(text) if text is not None else None
        except hclparse.HCLSyntaxError:
            items = None
        if items is None:
            folder.root = folder.unread = True
            continue
        for item in items:
            body = item.body or ()
            if item.name == "provider" or (
                item.name == "terraform" and any(x.name in ("backend", "cloud") for x in body)
            ):
                folder.root = True
            for sub in body if item.name == "module" else ():
                source = hclparse.literal(sub.expr) if sub.name == "source" else None
                if source and source.startswith(("./", "../")):
                    folder.calls.add(_from_top(posixpath.join(here, source)))
    return out


def _from_top(path: str) -> str:
    clean = posixpath.normpath(path)
    return "" if clean == "." else clean


def used(root: str, found: Mapping[str, Folder]) -> frozenset[str]:
    """The project's directory and every directory it reaches through local modules. One that does
    not exist is in the result too: the safety screen refuses it."""
    seen: set[str] = set()
    todo = [root]
    while todo:
        here = todo.pop()
        if here not in seen:
            seen.add(here)
            todo.extend(found[here].calls if here in found else ())
    return frozenset(seen)


def discover(found: Mapping[str, Folder]) -> list[str]:
    """The directories that are root modules."""
    called = {c for name, f in found.items() for c in f.calls if c != name}
    return sorted(d for d, f in found.items() if d not in called and (f.root or not d))


def _owner(path: str, dirs: Iterable[str]) -> str | None:
    """The directory with configuration that a file belongs to: its own, or the nearest above."""
    known = set(dirs)
    here = posixpath.dirname(path)
    while here and here not in known:
        here = posixpath.dirname(here)
    return here if here in known else None


@dataclass(frozen=True)
class Selection:
    projects: tuple[Project, ...]
    orphans: tuple[str, ...]  # changed files with configuration or values that no project uses
    known: int  # projects there are, changed or not
    shared: frozenset[str] = frozenset()  # directories more than one of them uses
    absent: tuple[str, ...] = ()  # configured, with no configuration on either side


def touches(entry: str, dirs: Iterable[str]) -> bool:
    """Whether a tree entry is a file of one of the directories, one of them, or above one."""
    return posixpath.dirname(entry) in dirs or any(f"{d}/".startswith(f"{entry}/") for d in dirs)


def select(
    configured: tuple[Project, ...],
    base: Files,
    head: Files,
    changed: Iterable[str],
    links: Mapping[str, str | None] | None = None,
) -> Selection:
    """The projects a pull request changes: a file of theirs, of a module they use, or a variable
    file they name. Both sides count, so removing a project or a module call is a change too.

    A file outside those directories counts when the project's code has its name in it, as in
    `file("${path.module}/../../sizes.yaml")`. One whose name is computed is not found.

    `links` are the entries of either side that were not exported, with what a symlink points to:
    a change there is a change of the project that has the link. With a configured list, a root
    module that the pull request adds is a project too: the list it is checked with is older.

    What tofu would read and no project uses is an orphan: it may be a project nobody knows of."""
    links = links or {}
    sides = folders(base), folders(head)
    every = {*sides[0], *sides[1]}
    if configured:
        old = {p.dir for p in configured} | {*discover(sides[0])}
        new = [d for d in discover(sides[1]) if d not in old]
        known = (*configured, *(Project(d, label(Project(d))) for d in new))
    else:
        known = tuple(Project(d) for d in sorted({x for s in sides for x in discover(s)}))
    paths = sorted(changed)
    owners = {p: _owner(p, every) for p in paths}
    code = {
        folder: "\n".join(
            text
            for side in (base, head)
            for path, text in side.items()
            if text and path.endswith(CONFIG) and posixpath.dirname(path) == folder
        )
        for folder in (every if any(not loaded_by_tofu(p) for p in paths) else ())
    }
    named = {f for p in known for f in p.var_files}
    out, seen, users = [], set(), Counter[str]()
    for project in known:
        reach = used(project.dir, sides[0]) | used(project.dir, sides[1])
        users.update(reach)
        # A variable file that projects name is theirs, not of every workspace of its directory.
        mine = {p for p in paths if owners[p] in reach and not (_loose(p) and p in named)}
        # OpenTofu loads these only from the directory it plans.
        mine -= {p for p in mine if is_var_file(p) and posixpath.dirname(p) != project.dir}
        ours = {
            e: to
            for e, to in links.items()
            if touches(e, reach) or _owner(e, every) in reach or e in project.var_files
        }
        mine |= {p for p in paths if p in ours}
        mine |= {p for p in paths for to in ours.values() if to and f"{p}/".startswith(f"{to}/")}
        mine |= {p for p in paths if p in project.var_files}
        mine |= {
            p
            for p in paths
            if p not in mine
            and not loaded_by_tofu(p)
            and any(posixpath.basename(p) in code.get(d, "") for d in reach)
        }
        seen |= {p for p in mine if not _loose(p) or p in project.var_files}
        if mine:
            out.append(project)
    unused = [text for d, text in code.items() if d not in users]
    unused += [t for side in (base, head) for f, t in side.items() if t and _terragrunt(f, (side,))]
    orphans = tuple(
        p
        for p in paths
        if p not in seen
        and (
            loaded_by_tofu(p)
            or _loose(p)
            or _terragrunt(p, (base, head))
            or (p in links and _may_hold_code(links[p], every))
            or any(_named_in(p, text) for text in unused)
        )
    )
    shared = frozenset(d for d, n in users.items() if n > 1)
    absent = tuple(p.name for p in configured if p.dir not in every)
    if len(out) == 1 and len(known) == 1 and out[0].plain and not out[0].name:
        return Selection(tuple(out), orphans, 1, shared)
    return Selection(tuple(_named(out)), orphans, len(known), shared, absent)


def _named_in(path: str, code: str) -> bool:
    """Whether a string of the code ends in the file's name, as in `"${path.module}/x.yaml"`."""
    name = posixpath.basename(path)
    return any(f'{before}{name}"' in code for before in ('"', "/", "}"))


def _may_hold_code(target: str | None, folders: Iterable[str]) -> bool:
    """Whether a link or submodule can bring configuration: unknown, or it points to some."""
    return (
        target is None
        or target.endswith(CONFIG)
        or any(f"{d}/".startswith(f"{target}/") for d in folders)
    )


def _terragrunt(path: str, sides: Iterable[Files]) -> bool:
    """A file of a Terragrunt repository, which decides what is planned."""
    base = posixpath.basename(path)
    if not base.endswith(".hcl") or base.endswith((".lock.hcl", ".pkr.hcl")) or base[0] == ".":
        return False
    return any(posixpath.basename(f) in TERRAGRUNT for side in sides for f in side)


def _loose(path: str) -> bool:
    """A variable file that OpenTofu reads only when it is told to."""
    return path.endswith((".tfvars", ".tfvars.json")) and not is_var_file(path)


def _named(projects: list[Project]) -> list[Project]:
    return [replace(p, name=p.name or label(p)) for p in projects]


def label(p: Project) -> str:
    return f"{p.dir or '.'}{f' ({p.workspace})' if p.workspace else ''}"
