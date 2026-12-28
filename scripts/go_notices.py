#!/usr/bin/env python3
"""Write third_party/go-notices.txt: the notices of the Go code inside the image's two binaries.

OpenTofu and the AWS provider are single files with several hundred Go modules linked into them, and
their archives carry only their own licence (ADR-0059). Each binary records the modules it was built
from, with the hash of each. This downloads those modules, checks them against these hashes, and
collects every licence and notice file in them.

    python -I scripts/go_notices.py EMPTY_OR_EARLIER_DIR     # needs network, about 1 GB

Run it after a change of a version in the Dockerfile; tests/security/test_notices.py says when. A
licence it does not know, or a module without one, stops it: that is a decision for a person.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import sys
import time
import zipfile
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "third_party" / "go-notices.txt"
PIN = re.compile(r"ADD --checksum=sha256:([0-9a-f]{64}) \\\s+(https://github\.com/\S+\.zip) ")
# Go puts these around the list of modules (runtime/debug, cmd/go/internal/modload).
START = bytes.fromhex("3077af0c9274080241e1c107e6d618e6")
END = bytes.fromhex("f932433186182072008242104116d8f2")
NOTICE = re.compile(r"(licen[cs]e|copying|copyright|notice|unlicense|patents)", re.I)
CODE = re.compile(r"\.(go|s|c|h|py|sh|js|ts|ya?ml|json|tmpl|snap)$", re.I)

# Words that tell a licence. Only for the overview and for the check: what counts is the text.
KINDS = (
    ("AGPL", r"gnu affero general public license"),
    ("LGPL", r"gnu (lesser|library) general public license"),
    ("GPL", r"gnu general public license"),
    ("BUSL-1.1", r"business source license"),
    ("SSPL", r"server side public license"),
    ("Apache-2.0", r"apache license,? version 2\.0"),
    ("MIT", r"permission is hereby granted, free of charge"),
    ("BSD", r"redistributions? (of|in) source code must|redistribution and use in source"),
    ("ISC", r"permission to use, copy, modify, and( or)? distribute this software"),
    ("CC0-1.0", r"cc0 1\.0 universal"),
    ("Unlicense", r"free and unencumbered software released into the public domain"),
    ("CC-BY", r"creative commons attribution"),
)
ALLOWED = {"Apache-2.0", "BSD", "CC-BY", "CC0-1.0", "ISC", "MIT", "MPL-2.0", "Unlicense"}


GO = "Go standard library"


class Refused(ValueError):
    pass


@dataclass(frozen=True, order=True)
class Module:
    path: str
    version: str
    sum: str  # "" for a directory of the program's own repository


@dataclass
class Program:
    name: str
    version: str
    go: str
    modules: list[Module]


@dataclass
class Notices:
    texts: dict[str, str] = field(default_factory=dict)  # file name in the module -> text


def pins(dockerfile: str) -> dict[str, str]:
    """Address -> SHA-256 of each archive the image is built from."""
    return {url: sha for sha, url in PIN.findall(dockerfile + " ")}


def program(url: str, binary: bytes) -> Program:
    start = binary.find(START)
    end = binary.find(END, start)
    go = re.search(rb"\xff Go buildinf:.{0,64}?(go1\.\d+(?:\.\d+)?)", binary, re.S)
    if start < 0 or end < 0 or not go:
        raise Refused(f"{url}: no list of Go modules in the binary")
    found: list[Module] = []
    for line in binary[start + len(START) : end].decode().splitlines():
        kind, *rest = line.split("\t")
        if kind == "dep":
            found.append(Module(*[*rest, "", ""][:3]))
        elif kind == "=>":  # used in place of the module on the line before
            found[-1] = Module(*[*rest, "", ""][:3])
    tag = url.split("/")[-2]
    return Program(url.split("/")[4], tag, go[1].decode(), sorted(set(found)))


def dirhash(archive: zipfile.ZipFile) -> str:
    """Go's `h1:` hash: SHA-256 over the sorted list of the files' SHA-256 (x/mod/sumdb/dirhash)."""
    names = archive.namelist()
    if len(set(names)) != len(names) or any("\n" in n for n in names):
        raise Refused("file names that can hide a file from the hash")  # Go refuses them too
    lines = (
        f"{hashlib.sha256(archive.read(name)).hexdigest()}  {name}\n"
        for name in sorted(names, key=str.encode)
    )
    return "h1:" + base64.b64encode(hashlib.sha256("".join(lines).encode()).digest()).decode()


def escaped(path: str) -> str:
    """The module proxy writes a capital letter as `!` and the small one."""
    return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), path)


def address(module: Module) -> str:
    return f"https://proxy.golang.org/{escaped(module.path)}/@v/{escaped(module.version)}.zip"


def collect(module: Module, data: bytes) -> Notices:
    archive = zipfile.ZipFile(io.BytesIO(data))
    if dirhash(archive) != module.sum:
        raise Refused(f"{module.path} {module.version}: not the code the binary was built from")
    out = Notices()
    for name in sorted(archive.namelist()):
        short = name.removeprefix(f"{module.path}@{module.version}/")
        base = short.rsplit("/", 1)[-1]
        if NOTICE.search(base) and not CODE.search(base) and "testdata/" not in short:
            out.texts[short] = clean(archive.read(name).decode("utf-8", errors="replace"))
    return out


def clean(text: str) -> str:
    lines = text.replace("\r\n", "\n").replace("\f", "").splitlines()
    return "\n".join(ln.rstrip() for ln in lines).strip("\n") + "\n"


def kinds(text: str) -> set[str]:
    flat = re.sub(r"[\s*/#]+", " ", text.lower())
    if "mozilla public license" in flat[:400]:
        return {"MPL-2.0"}  # its text names the GNU licences, as licences it can be combined with
    if re.search(KINDS[5][1], flat[:400]):
        flat = flat.split("end of terms and conditions")[-1] + " apache license, version 2.0"
    return {kind for kind, pattern in KINDS if re.search(pattern, flat)}


def judge(who: str, notices: Notices) -> set[str]:
    found: set[str] = set()
    for name, text in notices.texts.items():
        found |= kinds(text)
        if re.match(r"(licen[cs]e|copying)", name.rsplit("/", 1)[-1], re.I) and not kinds(text):
            raise Refused(f"{who}: what licence is {name}?")
    if not found:
        raise Refused(f"{who}: no licence found in {sorted(notices.texts) or 'any file'}")
    if found - ALLOWED:
        raise Refused(f"{who}: {', '.join(sorted(found - ALLOWED))} (ADR-0056)")
    return found


def render(
    archives: dict[str, str], programs: Iterable[Program], got: dict[Module, Notices]
) -> str:
    """The texts once each, and for every module which of them it carries."""
    programs = sorted(programs, key=lambda p: p.name)
    numbers: dict[str, int] = {}
    parts = [
        "Notices for the Go code inside the container image of EmissionGate",
        "",
        "The image contains the programs below, unchanged. Each has the listed Go modules, and",
        "Go's own library, linked into it. This file has all their licence and notice files.",
        "Written by scripts/go_notices.py from the modules themselves; do not edit it.",
        "",
        "The source code of a module is at the address beside it. The source code of the programs",
        "is in the image with `-sources` at the end of its tag, and on github.com/opentofu.",
        "",
        "Archives in the image:",
        *(f"  sha256:{sha}  {url}" for url, sha in sorted(archives.items())),
    ]
    for p in programs:
        parts += ["", "=" * 100, f"{p.name} {p.version}, built with {p.go}", "=" * 100, ""]
        for m in p.modules:
            texts = got[m].texts
            for text in texts.values():
                numbers.setdefault(text, len(numbers) + 1)
            if m.path == GO:
                where = f"https://go.googlesource.com/go/+/refs/tags/{m.version}"
            else:
                where = address(m) if m.sum else f"{p.name} {p.version}, directory {m.path}"
            parts += [f"{m.path} {m.version}  [{', '.join(sorted(judge(m.path, got[m])))}]"]
            parts += [f"    {where}"]
            parts += [f"    {name}: text {numbers[text]}" for name, text in sorted(texts.items())]
    for text, number in numbers.items():
        parts += ["", "=" * 100, f"Text {number}", "=" * 100, "", text.rstrip("\n")]
    return "\n".join(parts) + "\n"


def fetch(client: httpx.Client, url: str, kept: Path, sha: str = "") -> bytes:
    file = kept / hashlib.sha256(url.encode()).hexdigest()
    for wait in (1, 5, 20, None):
        if file.exists():
            break
        try:
            answer = client.get(url)
            answer.raise_for_status()
            file.write_bytes(answer.content)
        except httpx.TransportError:  # an address that does not exist is no reason to try again
            if wait is None:
                raise
            time.sleep(wait)
    data = file.read_bytes()
    if sha and hashlib.sha256(data).hexdigest() != sha:
        raise Refused(f"{url}: not the file the Dockerfile names")
    return data


def main(kept: Path) -> None:
    archives = pins((ROOT / "Dockerfile").read_text(encoding="utf-8"))
    if len(archives) != 4:
        raise Refused(f"{len(archives)} archives in the Dockerfile, not 4")
    programs: dict[str, Program] = {}
    got: dict[Module, Notices] = {}
    with httpx.Client(timeout=300, follow_redirects=True) as client:
        for url, sha in sorted(archives.items()):
            with zipfile.ZipFile(io.BytesIO(fetch(client, url, kept, sha))) as z:
                largest = max(z.infolist(), key=lambda i: i.file_size)
                new = program(url, z.read(largest))
            if programs.setdefault(new.name, new) != new:
                raise Refused(f"{new.name}: the architectures have different modules")

        def one(module: Module) -> None:
            got[module] = collect(module, fetch(client, address(module), kept))

        with ThreadPoolExecutor(12) as pool:
            list(pool.map(one, {m for p in programs.values() for m in p.modules if m.sum}))
        raw = "https://raw.githubusercontent.com"
        for p in programs.values():
            for m in (m for m in p.modules if not m.sum):  # a directory of the program's repository
                url = f"{raw}/opentofu/{p.name}/{p.version}/{m.path.removeprefix('./')}/LICENSE"
                got[m] = Notices({"LICENSE": clean(fetch(client, url, kept).decode())})
            go = Module(GO, p.go, "")
            url = f"{raw}/golang/go/{p.go}/LICENSE"
            got[go] = Notices({"LICENSE": clean(fetch(client, url, kept).decode())})
            p.modules.insert(0, go)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(render(archives, programs.values(), got), encoding="utf-8", newline="\n")
    sys.stdout.write(f"{len(got)} modules, {OUT.stat().st_size // 1024} KiB\n")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        raise SystemExit(__doc__)
    try:
        main(Path(sys.argv[1]))
    except (Refused, httpx.HTTPError) as exc:
        raise SystemExit(f"{type(exc).__name__}: {exc}") from None
