"""The image carries the notices of the Go code in its binaries (ADR-0059). No network."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("go_notices", ROOT / "scripts" / "go_notices.py")
assert spec and spec.loader
go_notices = importlib.util.module_from_spec(spec)
sys.modules["go_notices"] = go_notices  # dataclasses look their module up
spec.loader.exec_module(go_notices)
Module, Notices, Refused = go_notices.Module, go_notices.Notices, go_notices.Refused

FILE = (ROOT / "third_party" / "go-notices.txt").read_text(encoding="utf-8")
MIT = "Permission is hereby granted, free of charge, to any person\n"


def test_the_notices_are_of_the_archives_in_the_dockerfile() -> None:
    """After a new version: python -I scripts/go_notices.py DIR."""
    pins = go_notices.pins((ROOT / "Dockerfile").read_text(encoding="utf-8"))
    listed = dict(re.findall(r"^  sha256:([0-9a-f]{64})  (\S+)$", FILE, re.M))
    assert len(pins) == 4 and {url: sha for sha, url in listed.items()} == pins
    assert FILE.startswith(go_notices.render(pins, [], {}))  # written by the script as it is now


def test_every_module_has_a_text_that_is_there() -> None:
    lists = FILE[: FILE.index("\nText 1\n")]
    modules = re.findall(r"^(\S.*) \[([^]\n]+)\]\n    \S.*\n((?:    .+: text \d+\n)+)", lists, re.M)
    assert len(modules) == len(re.findall(r"^    .*(?:https://|, directory )", lists, re.M)) > 500
    used = {int(n) for *_, texts in modules for n in re.findall(r": text (\d+)$", texts, re.M)}
    there = re.findall(r"^={100}\nText (\d+)\n={100}\n\n(?=\S| )", FILE, re.M)
    assert used == set(map(int, there)) == set(range(1, len(there) + 1))
    assert {k for _, kinds, _ in modules for k in kinds.split(", ")} <= go_notices.ALLOWED


def _zip(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


def test_a_module_is_the_one_in_the_binary_or_is_refused() -> None:
    files = {
        "example.org/M@v1.0.0/b.go": "package m\n",
        "example.org/M@v1.0.0/LICENSE": MIT,
        "example.org/M@v1.0.0/vendor/x/COPYING": "ISC\r\n",
        "example.org/M@v1.0.0/license.go": "package m\n",
        "example.org/M@v1.0.0/testdata/LICENSE": "not ours",
    }
    # by hand, as `sha256sum $(find . -type f | sort) | sha256sum` would do it
    lines = "".join(
        f"{hashlib.sha256(files[n].encode()).hexdigest()}  {n}\n" for n in sorted(files)
    )
    h1 = "h1:" + base64.b64encode(hashlib.sha256(lines.encode()).digest()).decode()
    module = Module("example.org/M", "v1.0.0", h1)
    got = go_notices.collect(module, _zip(files))
    assert got.texts == {"LICENSE": MIT, "vendor/x/COPYING": "ISC\n"}
    assert go_notices.address(module) == "https://proxy.golang.org/example.org/!m/@v/v1.0.0.zip"
    with pytest.raises(Refused):
        go_notices.collect(module, _zip(files | {"example.org/M@v1.0.0/b.go": "package evil\n"}))
    # `b.go` folded into the name of the file before it: the same hash, and one file less
    first, second, *rest = sorted(files)
    folded = f"{first}\n{hashlib.sha256(files[second].encode()).hexdigest()}  {second}"
    with pytest.raises(Refused, match="hide"):
        go_notices.collect(module, _zip({folded: files[first]} | {n: files[n] for n in rest}))


def test_the_modules_are_read_from_the_binary_and_a_replaced_one_counts() -> None:
    info = "path\tx\nmod\tx\tv1\t\ndep\ta\tv1\th1:a=\ndep\tb\tv1\n=>\tc\tv2\th1:c=\nbuild\t-x=y\n"
    binary = b"..\xff Go buildinf:\x08\x02" + b"\0" * 16 + b"\x08go1.27.5" + b"..."
    binary += go_notices.START + info.encode() + go_notices.END
    url = "https://github.com/opentofu/opentofu/releases/download/v1.2.3/x.zip"
    p = go_notices.program(url, binary)
    assert (p.name, p.version, p.go) == ("opentofu", "v1.2.3", "go1.27.5")
    assert p.modules == [Module("a", "v1", "h1:a="), Module("c", "v2", "h1:c=")]
    with pytest.raises(Refused):
        go_notices.program(url, b"no Go program")


@pytest.mark.parametrize(
    "texts",
    [
        {},
        {"NOTICE": "Copyright A\n"},
        {"LICENSE": "All rights reserved.\n"},
        {"LICENSE": MIT, "sub/LICENSE": "All rights reserved.\n"},
        {"LICENSE": MIT, "sub/LICENSE": "Business Source License 1.1\n"},
        {"LICENSE": MIT, "COPYING": "GNU GENERAL PUBLIC LICENSE\n Version 3\n"},
        {"LICENSE": "GNU LESSER GENERAL PUBLIC LICENSE\n"},
    ],
)
def test_a_licence_nobody_decided_on_stops_it(texts: dict[str, str]) -> None:
    with pytest.raises(Refused):
        go_notices.judge("m", Notices(texts))


def test_a_licence_behind_another_one_is_seen() -> None:
    apache = "Apache License\nVersion 2.0\n...\nEND OF TERMS AND CONDITIONS\n"
    assert go_notices.kinds(apache) == {"Apache-2.0"}
    assert go_notices.kinds(apache + "GNU General Public License") == {"Apache-2.0", "GPL"}
    assert go_notices.kinds("Mozilla Public License Version 2.0 … GNU General Public License") == {
        "MPL-2.0"
    }
