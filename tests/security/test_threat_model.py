"""The threat model and its tests stay in step (ENTERPRISE_READINESS E1, security regression suite).

`docs/THREAT_MODEL.md` lists each control with the tests that prove it. This fails when a control
marked built names no test, or names one that is missing or skipped, and when a security test file
is cited nowhere. It checks the mapping, not whether a test is good: that is for review.
"""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
DOC = ROOT / "docs" / "THREAT_MODEL.md"
HEADER = ["ID", "Threat", "STRIDE", "Control", "Status", "Tests"]
CITATION = re.compile(r"`(test_\w+\.py)::(test_\w+)`")


def _rows() -> dict[str, dict[str, str]]:
    """Every threat, by ID. A table that is malformed fails here instead of being skipped."""
    text = DOC.read_text(encoding="utf-8")
    body = text.split("\n## Threats and controls", 1)[1].split("\n## ", 1)[0]
    rows: dict[str, dict[str, str]] = {}
    for section in re.split(r"^### ", body, flags=re.M)[1:]:
        boundary = section.split(" ", 1)[0]
        lines = [ln for ln in section.splitlines() if ln.lstrip().startswith("|")]
        table = [[c.strip() for c in re.split(r"(?<!\\)\|", ln)[1:-1]] for ln in lines]
        assert table[0] == HEADER, boundary
        for cells in table[2:]:
            assert len(cells) == len(HEADER), f"{boundary}: {cells[0]} has {len(cells)} cells"
            row = dict(zip(HEADER, cells, strict=True))
            assert re.fullmatch(rf"{boundary}\.[1-9]\d*", row["ID"]), row["ID"]
            assert row["ID"] not in rows, f"{row['ID']} is used twice"
            rows[row["ID"]] = row
    return rows


ROWS = _rows()
BUILT = {k: v for k, v in ROWS.items() if v["Status"] == "built"}


def _functions(path: Path) -> dict[str, list[str]]:
    """Test functions in a file, each with its decorators as source text."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name: [ast.unparse(d) for d in node.decorator_list]
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }


def test_the_tables_were_read() -> None:
    assert {k.split(".")[0] for k in ROWS} == {
        "B1",
        "B2",
        "B3",
        "B4",
        "B5",
        "B6",
        "B7",
        "B8",
        "B9",
        "B10",
    }
    # Listed by hand, so removing a control, or no longer calling it built, is a visible change.
    expected = {"B1": 10, "B2": 3, "B3": 8, "B4": 7, "B5": 11, "B6": 6, "B7": 7, "B8": 5, "B9": 14}
    built = {f"{b}.{n}" for b, last in expected.items() for n in range(1, last + 1)} | {
        "B2.5",
        "B2.6",
        "B2.7",
        "B2.8",
        "B2.9",
        "B2.10",
        "B2.11",
        "B5.13",
        "B5.14",
        "B5.15",
        "B5.16",
        "B5.17",
        "B5.18",
        "B5.19",
        "B5.20",
        "B7.9",
        "B7.10",
        "B7.11",
        "B7.12",
        "B7.13",
        "B7.14",
        "B8.6",
        "B8.8",
        "B8.9",
        *(f"B10.{n}" for n in (2, 3, 4, 5, 6, 7, 8, 10, 13, 14, 15, 18)),
    }
    assert set(BUILT) == built


@pytest.mark.parametrize("rid", ROWS)
def test_status_is_one_of_the_defined_words(rid: str) -> None:
    status = ROWS[rid]["Status"]
    assert re.fullmatch(r"built|open|later \(.*\bE\d+\b.*\)", status), f"{rid}: {status!r}"


@pytest.mark.parametrize("rid", BUILT)
def test_a_built_control_names_tests_that_exist_and_run(rid: str) -> None:
    cell = BUILT[rid]["Tests"]
    cited = CITATION.findall(cell)
    assert cited, f"{rid} is marked built but names no test"
    assert CITATION.sub("", cell).replace("<br>", "").strip() == "", f"{rid}: unreadable {cell!r}"
    in_suite = False
    for name, function in cited:
        (path,) = TESTS.rglob(name)
        found = _functions(path)
        assert function in found, f"{rid}: {name} has no {function}"
        for decorator in found[function]:
            assert not re.match(r"pytest\.mark\.(skip|xfail)\b", decorator), f"{rid}: {name}"
        in_suite |= path.parent.name == "security"
    assert in_suite, f"{rid}: at least one of its tests belongs in tests/security/"


def test_every_security_test_file_proves_a_listed_control() -> None:
    cited = {name for row in BUILT.values() for name, _ in CITATION.findall(row["Tests"])}
    files = {p.name for p in (TESTS / "security").glob("test_*.py")} - {Path(__file__).name}
    assert files <= cited, f"cited by no control: {sorted(files - cited)}"


def test_every_cited_test_is_in_the_ci_run(request: pytest.FixtureRequest) -> None:
    """Whatever the cause (options, a hook, an empty parametrize), a cited test that CI does not
    collect fails here. One that CI skips fails the session (tests/conftest.py)."""
    if os.environ.get("EG_REQUIRE_TOFU") != "1":
        return  # a partial local run is fine
    ran = {(Path(i.path).name, getattr(i, "originalname", i.name)) for i in request.session.items}
    cited = {c for row in BUILT.values() for c in CITATION.findall(row["Tests"])}
    assert cited <= ran, sorted(cited - ran)


def test_ci_runs_the_whole_suite_strictly() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'EG_REQUIRE_TOFU: "1"' in ci and "make test demo-offline" in ci
    # nothing after pytest that could leave tests out, only the count of the lines that they run
    whole = r"^test:\n\t(?:COVERAGE_\w+=\S+ )*\S*pytest(?: --cov)?$"
    assert re.search(whole, (ROOT / "Makefile").read_text(encoding="utf-8"), re.M)
