"""Links in our documentation lead somewhere, and what we promise to buyers stays complete (E8)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from emissiongate.core.methodology import METHODOLOGY_VERSION

ROOT = Path(__file__).resolve().parents[2]
PAGES = [
    p
    for p in sorted([*ROOT.glob("*.md"), *ROOT.glob("docs/**/*.md"), *ROOT.glob(".github/*.md")])
    if not {"hackathon", "sample-run"} & set(p.relative_to(ROOT).parts)
]
PACK = sorted((ROOT / "docs" / "compliance").glob("*.md"))


def _prose(page: Path) -> str:
    text = page.read_text(encoding="utf-8")
    text = re.sub(r"(?ms)^\s*(`{3,}).*?^\s*\1", "", text)
    return re.sub(r"`[^`\n]*`", lambda m: re.sub(r"[\[\]()]", "", m[0]), text)


def _anchors(page: Path) -> set[str]:
    """As GitHub makes them from headings, and those that a page sets itself."""
    out = set(re.findall(r'<a id="([^"]+)"', page.read_text(encoding="utf-8")))
    for title in re.findall(r"(?m)^#{1,6} (.+?) *$", _prose(page)):
        title = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", title)
        slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        n = 0
        while (found := f"{slug}-{n}" if n else slug) in out:
            n += 1
        out.add(found)
    return out


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_every_link_to_a_file_or_a_heading_leads_there(page: Path) -> None:
    broken = []
    for link in re.findall(r"\]\(([^)\s]+)\)", _prose(page)):
        if re.match(r"[a-z]+:", link):
            continue
        name, _, anchor = link.partition("#")
        target = (page.parent / name).resolve() if name else page
        if not target.exists() or (
            anchor and target.suffix == ".md" and anchor not in _anchors(target)
        ):
            broken.append(link)
    assert broken == []


def test_the_pack_is_complete_and_says_what_it_is() -> None:
    index = (ROOT / "docs" / "compliance" / "README.md").read_text(encoding="utf-8")
    assert "No lawyer has reviewed it, and nothing here is legal advice." in index
    for page in PACK:
        text = page.read_text(encoding="utf-8")
        assert page.name == "README.md" or f"({page.name})" in index, page.name
        assert re.search(r"\b\d{1,2} December 2026|as of version", text, re.I) or (
            page.name == "LEGAL_QUESTIONS.md"
        ), f"{page.name}: as of when?"


def test_every_task_of_the_ssdf_has_an_answer() -> None:
    """SP 800-218 version 1.1: 19 practices, 42 tasks. Numbers that it has moved are left out."""
    tasks = (
        "PO.1.1-3 PO.2.1-3 PO.3.1-3 PO.4.1-2 PO.5.1-2 PS.1.1-1 PS.2.1-1 PS.3.1-2 PW.1.1-3 PW.2.1-1 "
        "PW.4.1-2 PW.4.4-4 PW.5.1-1 PW.6.1-2 PW.7.1-2 PW.8.1-2 PW.9.1-2 RV.1.1-3 RV.2.1-2 RV.3.1-4"
    )
    wanted = [
        f"{practice}.{n}"
        for practice, first, last in re.findall(r"(\w\w\.\d)\.(\d)-(\d)", tasks)
        for n in range(int(first), int(last) + 1)
    ]
    text = (ROOT / "docs" / "compliance" / "SSDF.md").read_text(encoding="utf-8")
    rows = re.findall(r"(?m)^\| (\w\w\.\d\.\d) \| [^|]+ \| (yes|partly|no) \| \S", text)
    assert [task for task, _ in rows] == wanted and len(wanted) == 42


def test_no_page_has_a_mail_address_of_a_person() -> None:
    allowed = r"@(.*\.)?(example(\.org|\.com|\.net)?|invalid|anthropic\.com|noreply\.github\.com)$"
    for page in [*PAGES, *(ROOT / ".github").rglob("*.yml")]:
        found = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", page.read_text(encoding="utf-8"))
        people = [a for a in found if not re.search(allowed, a) and re.search(r"[a-z]$", a)]
        assert people == [], page.name


@pytest.mark.parametrize("page", ["METHODOLOGY.md", "review/methodology-review-pack.md"])
def test_pages_name_the_version_of_the_method_that_is_in_use(page: str) -> None:
    """Somebody who reviews the method has to know which one."""
    text = (ROOT / "docs" / page).read_text(encoding="utf-8")
    said = re.findall(r"\*\*Version (\d+\.\d+)\*\*|This is version (\d+\.\d+) of the method", text)
    assert ["".join(s) for s in said] == [METHODOLOGY_VERSION]
