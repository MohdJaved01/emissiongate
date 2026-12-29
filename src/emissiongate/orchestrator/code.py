"""The code of a commit, and whether OpenTofu may plan it (THREAT_MODEL B1). For both modes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from emissiongate.core import hclparse, projects, safety
from emissiongate.core.ledger import Ledger
from emissiongate.core.projects import Project
from emissiongate.tools import gitrefs


def _screen_text(path: Path) -> str | None:
    """A file's text for the safety screen: strict UTF-8 (what OpenTofu reads), else None."""
    if path.stat().st_size > hclparse.MAX_CHARS * 4:
        return None
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None


def texts(where: Path, tree: gitrefs.ExportedTree) -> dict[str, str | None]:
    """The files of a commit. One with configuration that was not exported is there without its
    text, so that its directory counts as one that cannot be read."""
    out: dict[str, str | None] = {f: _screen_text(where / f) for f in tree.files}
    return out | {r.path: None for r in tree.refused if r.path and r.path.endswith(safety.CONFIG)}


def concerns(refused: gitrefs.Refused, dirs: frozenset[str], project: Project) -> bool:
    """Whether a tree entry that was not exported is in, or in place of, what a project uses."""
    path = refused.path
    if path is None:  # its name is not text, so nothing is known of its place
        return True
    return any(not d or path == d or f"{path}/".startswith(f"{d}/") for d in dirs) or any(
        f"{x}/".startswith(f"{path}/") for x in (*dirs, *project.var_files)
    )


@dataclass(frozen=True)
class Tree:
    """A commit's files, copied out of the repository. What is only on the disk is not in it: a
    file with variables that nobody committed can hold secrets."""

    top: Path  # the copy
    commit: str
    directory: str  # what is planned, from the top; "" is the top
    files: dict[str, str | None]
    refused: tuple[gitrefs.Refused, ...]

    @property
    def folder(self) -> Path:
        return self.top / self.directory


def of_commit(where: Path, ref: str, dest: Path, ledger: Ledger, state: str) -> Tree:
    """The commit `ref` of the repository that `where` is in. `GitError` if it is in none."""
    top = gitrefs.toplevel(where)
    commit = gitrefs.rev_parse(top, ref)
    dest.mkdir(parents=True, exist_ok=True)
    tree = gitrefs.export_tree(top, commit, dest)
    directory = where.resolve().relative_to(top.resolve()).as_posix()
    ledger.append(
        state=state,
        kind="tool_call",
        agent="collector",
        tool="git.export_tree",
        detail={"sha": commit, "files": len(tree.files), "refused": len(tree.refused)},
    )
    directory = "" if directory == "." else directory
    return Tree(dest, commit, directory, texts(dest, tree), tuple(tree.refused))


def unsafe(tree: Tree, project: Project) -> list[str]:
    """Why OpenTofu must not plan it; [] if it may (ADR-0023, ADR-0024)."""
    found = projects.folders(tree.files)
    dirs = projects.used(project.dir, found)
    if project.dir not in found:
        return [f"there is no configuration in {project.dir or 'the top directory'}"]
    out = [str(p) for p in tree.refused if concerns(p, dirs, project)]
    return out + safety.problems(tree.files, project.dir, dirs, project.var_files)
