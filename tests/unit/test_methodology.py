"""Every figure names the version of the document that explains it (ADR-0041)."""

from __future__ import annotations

import re
from pathlib import Path

from emissiongate.core.methodology import GATE_VERSIONS, METHODOLOGY_VERSION, SCOPE

ROOT = Path(__file__).resolve().parents[2]


def test_the_document_and_the_code_have_one_version() -> None:
    text = (ROOT / "docs" / "METHODOLOGY.md").read_text(encoding="utf-8")
    assert re.findall(r"^\*\*Version (\d+\.\d+)\*\*", text, re.M) == [METHODOLOGY_VERSION]
    # newest first in its history, so a change of the version is explained
    versions = re.findall(r"^\| (\d+\.\d+) \|", text, re.M)
    assert versions and versions[0] == METHODOLOGY_VERSION
    assert GATE_VERSIONS[-1] == METHODOLOGY_VERSION and set(GATE_VERSIONS) <= set(versions)


def test_the_scope_says_what_is_left_out() -> None:
    assert "location-based" in SCOPE and "Not counted" in SCOPE
