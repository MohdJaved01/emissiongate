"""Check the built documentation site (ADR-0064): python scripts/check_site.py SITE_DIR

Every page must load only files of the site itself, carry the policy that tells the browser so, and
link only to pages and headings that are there.
"""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

LOADS = {
    "script": "src",
    "img": "src",
    "iframe": "src",
    "source": "src",
    "video": "src",
    "audio": "src",
    "embed": "src",
    "object": "data",
    "form": "action",
}
RELS = {"canonical", "next", "prev", "alternate"}  # say something and load nothing
HOME = "/emissiongate/"


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.loads: list[str] = []
        self.links: list[str] = []
        self.ids: set[str] = set()
        self.policy = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        self.ids |= {a[k] for k in ("id", "name") if a.get(k)}
        if tag in LOADS and a.get(LOADS[tag]):
            self.loads.append(a[LOADS[tag]])
        if tag == "link" and not set(a.get("rel", "").split()) <= RELS:
            self.loads.append(a.get("href", ""))
        if a.get("srcset"):
            self.loads += [part.split()[0] for part in a["srcset"].split(",") if part.strip()]
        if "style" in a:
            self.loads += re.findall(r"url\(['\"]?([^)'\"]+)", a["style"])
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        if tag == "meta" and a.get("http-equiv", "").lower() == "content-security-policy":
            self.policy = a.get("content", "")


def _outside(url: str) -> bool:
    parts = urlsplit(url)
    return bool(parts.netloc) or parts.scheme not in ("", "data")


def problems(site: Path) -> list[str]:
    pages: dict[Path, Page] = {}
    for file in sorted(site.rglob("*.html")):
        pages[file.resolve()] = page = Page()
        page.feed(file.read_text(encoding="utf-8"))
    out = [] if pages else ["there are no pages"]
    for file, page in pages.items():
        name = file.relative_to(site.resolve()).as_posix()
        if "default-src 'none'" not in page.policy or re.search(r"https?:|\*", page.policy):
            out.append(f"{name}: no Content-Security-Policy, or one that lets other hosts in")
        out += [f"{name}: loads {url}" for url in page.loads if _outside(url)]
        for link in page.links:
            parts = urlsplit(link)
            if parts.scheme or parts.netloc:
                continue
            path = unquote(parts.path)
            if path.startswith(HOME):  # the page for "not found" has links from the root
                target = site / path.removeprefix(HOME)
            else:
                target = file.parent / path if path else file
            target = target.resolve()
            target = target / "index.html" if target.is_dir() else target
            if not target.is_file():
                out.append(f"{name}: {link} leads nowhere")
            elif target in pages and parts.fragment:
                named = unquote(parts.fragment) in pages[target].ids
                out += [] if named else [f"{name}: {link} names no heading"]
    for sheet in sorted(site.rglob("*.css")):
        for url in re.findall(r"url\(['\"]?([^)'\"]+)", sheet.read_text(encoding="utf-8")):
            if _outside(url):
                out.append(f"{sheet.relative_to(site).as_posix()}: loads {url}")
    return out


def main() -> int:
    if len(sys.argv) != 2:
        sys.stderr.write(f"usage: {sys.argv[0]} SITE_DIR\n")
        return 2
    found = problems(Path(sys.argv[1]))
    sys.stderr.writelines(f"{p}\n" for p in found)
    return int(bool(found))


if __name__ == "__main__":
    raise SystemExit(main())
