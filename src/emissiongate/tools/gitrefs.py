"""Export a git ref of the infrastructure repo into a temporary directory (read-only git use).

The export is built from tree objects (`git ls-tree` + `git cat-file --batch`), not `git archive`,
so the pull request's own `.gitattributes` (`export-ignore`, `export-subst`) cannot change what is
planned (THREAT_MODEL B1). Symlinks and submodules are never written; they are returned as refusals.
"""

from __future__ import annotations

import os
import posixpath
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

BLOB_MODES = {"100644", "100755"}


class GitError(RuntimeError):
    code: int | None = None  # git's own exit code


class PartOfHistory(GitError):
    """The checkout is shallow, so git cannot tell."""


@dataclass(frozen=True)
class Merged:
    """What merging gives: a tree, and where its new objects are. The repository is only read."""

    tree: str
    objects: Path | None = None  # None: everything is in the repository itself
    theirs: Path | None = None  # the repository's own objects


class Refused(str):
    """An entry that is not exported, as text for people: `path: reason`."""

    path: str | None = None  # None if the name is not text
    target: str | None = None  # what a symlink points to, from the top, if it stays inside

    @classmethod
    def entry(cls, path: str, reason: str, target: str | None = None) -> Refused:
        out = cls(f"{path}: {reason}")
        out.path, out.target = path, target
        return out


@dataclass
class ExportedTree:
    sha: str
    files: list[str] = field(default_factory=list)  # posix paths relative to the export root
    refused: list[Refused] = field(default_factory=list)  # entries not exported, with the reason


# A pull request can commit a directory laid out as a bare repository, with a config of its own. If
# git found it (an --estate-dir below the checkout's root), reading a missing object would start a
# lazy fetch, which runs a command from that config (THREAT_MODEL B1.8). So: bare repositories are
# never discovered, nothing is ever fetched, and no hook or file-system monitor runs. Settings given
# with -c win over any repository's own.
HARDENED = (
    "-c",
    "safe.bareRepository=explicit",
    "-c",
    "protocol.allow=never",
    "-c",
    "core.fsmonitor=false",
    "-c",
    f"core.hooksPath={os.devnull}",
)


def _git(repo: Path, *args: str, stdin: bytes | None = None, merged: Merged | None = None) -> bytes:
    env = {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"  # `refs/replace` would show another commit than was asked
    if merged and merged.objects and merged.theirs:
        there = merged.theirs.as_posix().replace("\\", "\\\\").replace('"', '\\"')
        env["GIT_OBJECT_DIRECTORY"] = str(merged.objects)
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = f'"{there}"'
    proc = subprocess.run(  # noqa: S603 no shell; the callers here choose the arguments
        ["git", *HARDENED, "-C", str(repo), *args],  # noqa: S607 the user's own git (B2.8)
        input=stdin,
        capture_output=True,
        timeout=60,
        check=False,
        env=os.environ | env,
    )
    if proc.returncode != 0:
        error = GitError(proc.stderr.decode("utf-8", errors="replace").strip()[:500])
        error.code = proc.returncode
        raise error
    return proc.stdout


def rev_parse(repo: Path, ref: str) -> str:
    try:
        return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    except GitError as exc:
        why = f"the checkout has no commit {ref} (does it have fetch-depth: 0?): {exc}"
        raise GitError(why) from None


def toplevel(path: Path) -> Path:
    return Path(_git(path, "rev-parse", "--show-toplevel").decode("utf-8").strip())


def default_branch(repo: Path) -> str:
    """The branch a pull request would go to: the remote's default, or a usual name."""
    try:
        return _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").decode().strip()
    except GitError:
        pass
    for name in ("origin/main", "origin/master", "main", "master"):
        try:
            rev_parse(repo, name)
            return name
        except GitError:
            continue
    raise GitError("the default branch is not known; name it with --base")


def merge_base(repo: Path, a: str, b: str) -> str:
    """The commit where `b` left `a`."""
    one, two = rev_parse(repo, a), rev_parse(repo, b)
    try:
        return _git(repo, "merge-base", one, two).decode().strip()
    except GitError:
        raise GitError(f"{a} and {b[:12]} have no commit in common (a shallow clone?)") from None


def _names(raw: bytes) -> list[str]:
    return [n.decode("utf-8", errors="replace") for n in raw.split(b"\0") if n]


def changed(repo: Path, a: str, b: str | Merged) -> list[str]:
    """Paths that differ between two commits, or between one and what merging gives."""
    merged = b if isinstance(b, Merged) else None
    b = b.tree if isinstance(b, Merged) else b
    cmd = ("diff-tree", "-r", "-z", "--no-renames", "--name-only", a, b)
    return _names(_git(repo, *cmd, merged=merged))


def merge(repo: Path, base: str, head: str, objects: Path) -> Merged:
    """What merging `head` into `base` gives. New objects go to `objects`: nothing is written to
    the repository, and no commit is made. `GitError` if it cannot be told.

    `.gitattributes` is not read. In a checkout it is the pull request's, and could settle a
    conflict in a way that the platform does not. Nor are the repository's settings: they can name a
    program that merges, and code that ran there before may have written them. So git merges in an
    empty repository that only has this one's objects.
    """
    one, two = rev_parse(repo, base), rev_parse(repo, head)
    if _git(repo, "rev-list", "--max-count=1", one, f"^{two}") == b"":
        return Merged(two)  # the branch has everything the base has
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise PartOfHistory("the checkout has only a part of the history (it needs fetch-depth: 0)")
    theirs = _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    objects.mkdir(parents=True)
    into = Merged("", objects, Path(theirs.decode("utf-8").rstrip("\n")))
    empty = objects.with_name(f"{objects.name}.git")
    form = _git(repo, "rev-parse", "--show-object-format").decode().strip()
    _git(repo, "init", "--quiet", "--bare", "--template=", f"--object-format={form}", str(empty))
    nothing = _git(repo, "hash-object", "-t", "tree", "--stdin", stdin=b"").decode().strip()
    cmd = (
        "--git-dir=.",
        f"--attr-source={nothing}",
        "merge-tree",
        "--write-tree",
        "--no-messages",
        one,
        two,
    )
    try:
        out = _git(empty, *cmd, merged=into)
    except subprocess.TimeoutExpired:
        raise GitError("merging it takes too long") from None
    except GitError as exc:
        if exc.code == 1:
            raise GitError("there are conflicts, which somebody has to resolve") from None
        raise GitError(f"git cannot merge the two ({exc})") from None
    return replace(into, tree=out.decode().strip())


def contains(repo: Path, commit: str, ref: str) -> bool:
    """Whether `ref` is `commit` or comes after it. No if the repository does not have it."""
    try:
        return merge_base(repo, commit, ref) == commit
    except GitError:
        return False


def tracked(repo: Path, path: Path) -> list[str]:
    """What the checked-out commit has at `path`, or below it. The index is not asked: code that
    ran in the checkout may have changed it. On some disks `Plan.json` is `plan.json`."""
    here = path.relative_to(repo).as_posix().casefold()
    names = _names(_git(repo, "ls-tree", "-r", "-z", "--full-tree", "--name-only", "HEAD"))
    return [n for n in names if f"{n.casefold()}/".startswith(f"{here}/")]


def is_merge(repo: Path, base: str, head: str, objects: Path) -> bool:
    """Whether what is checked out is exactly what merging `head` into `base` gives."""
    merged = merge(repo, base, head, objects)
    tree = _git(repo, "rev-parse", "--verify", f"{merged.tree}^{{tree}}", merged=merged)
    return tree == _git(repo, "rev-parse", "--verify", "HEAD^{tree}")


def uncommitted(repo: Path) -> list[str]:
    """Paths with changes that are in no commit, and new files."""
    out = _git(repo, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all")
    return [n[3:] for n in _names(out)]


def read_blob(repo: Path, sha: str, path: str) -> bytes | None:
    """Contents of `path` at commit `sha`, or None if the commit has nothing there.

    Something else there (a symlink, a submodule, a directory), or in place of a directory on the
    way, is an error: the caller would take None for "not configured".
    """
    parts = path.split("/")
    for n in range(1, len(parts) + 1):
        name = "/".join(parts[:n])
        entries = [e for e in _git(repo, "ls-tree", "-z", sha, "--", name).split(b"\0") if e]
        if not entries:
            return None
        mode, kind, obj = entries[0].split(b"\t", 1)[0].decode().split()
        if n < len(parts) and kind != "tree":
            raise GitError(f"{name} is not a directory in the commit (a symlink or a submodule?)")
        if n == len(parts) and (kind != "blob" or mode not in BLOB_MODES):
            raise GitError(f"{name} is not a plain file in the commit (a symlink?)")
    return _git(repo, "cat-file", "blob", obj)


def _safe_rel(name: str) -> PurePosixPath | None:
    p = PurePosixPath(name)
    if p.is_absolute() or any(part in ("", ".", "..", ".git") for part in p.parts):
        return None
    return p


def _link(name: str, content: bytes) -> str | None:
    """Where the symlink `name` points, from the top of the repository. Only ever compared."""
    text = content[:4096].decode("utf-8", errors="replace")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(name), text))
    return None if text.startswith("/") or path.split("/")[0] in ("..", ".") else path


def export_tree(repo: Path, ref: str | Merged, dest: Path) -> ExportedTree:
    """Write the blobs of the tree at `ref` into `dest`; return the SHA, files and refusals."""
    merged = ref if isinstance(ref, Merged) else None
    sha = ref.tree if isinstance(ref, Merged) else rev_parse(repo, ref)
    out = ExportedTree(sha)
    blobs: list[tuple[PurePosixPath, str]] = []
    for raw in _git(repo, "ls-tree", "-r", "-z", "--full-tree", sha, merged=merged).split(b"\0"):
        if not raw:
            continue
        meta, name_b = raw.split(b"\t", 1)
        mode, kind, obj = meta.decode().split()
        try:
            name = name_b.decode("utf-8")
        except UnicodeDecodeError:
            out.refused.append(Refused(f"{name_b!r}: path is not UTF-8"))
            continue
        rel = _safe_rel(name)
        if rel is None:
            out.refused.append(Refused.entry(name, "unsafe path"))
        elif mode == "120000":
            target = _link(name, _git(repo, "cat-file", "blob", obj, merged=merged))
            out.refused.append(Refused.entry(name, "symlink (never followed)", target))
        elif kind == "commit":
            out.refused.append(Refused.entry(name, "submodule (not exported)"))
        elif kind == "blob" and mode in BLOB_MODES:
            blobs.append((rel, obj))
        else:
            out.refused.append(Refused.entry(name, f"unsupported tree entry mode {mode}"))
    dest.mkdir(parents=True, exist_ok=True)
    if blobs:
        batch = _git(
            repo,
            "cat-file",
            "--batch",
            stdin="".join(f"{o}\n" for _, o in blobs).encode(),
            merged=merged,
        )
        pos = 0
        for rel, obj in blobs:
            header_end = batch.index(b"\n", pos)
            got, kind, size = batch[pos:header_end].decode().split()
            if got != obj or kind != "blob":
                raise GitError(f"cat-file returned {got} {kind} for {obj}")
            start = header_end + 1
            content = batch[start : start + int(size)]
            pos = start + int(size) + 1  # trailing newline after each object
            target = dest.joinpath(*rel.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            out.files.append(rel.as_posix())
    written = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
    if written != set(out.files):
        raise GitError("exported files do not match the commit's tree")
    return out
