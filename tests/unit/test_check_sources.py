"""The monthly comparison of the factors' sources (ADR-0044). Files are made here; no network."""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent.parent / "scripts" / "check_sources.py"
spec = importlib.util.spec_from_file_location("check_sources", SCRIPT)
assert spec and spec.loader
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
grid = check.extract_grid
TODAY = dt.date(2027, 1, 3)
VENDORED = json.loads(grid.OUTPUT.read_text(encoding="utf-8"))


def _csv(regions: dict) -> bytes:
    lines = [f"Area,ISO 3 code,Year,Electricity source,{grid.INTENSITY}"]
    rows = {grid.COUNTRY[r]: v for r, v in regions.items()}
    lines += [
        f"{v['area']},{iso},{v['year']},Total generation,{v['g_per_kwh']}"
        for iso, v in rows.items()
    ]
    return "\n".join(lines).encode()


def _ccf(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Files with made-up content that are pinned as they are."""
    import hashlib

    pins = {}
    for name in check.extract_factors.SHA256:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
        pins[name] = hashlib.sha256(name.encode()).hexdigest()
    monkeypatch.setattr(check.extract_factors, "SHA256", pins)
    return root


def test_the_same_values_are_no_change() -> None:
    assert check.ember(_csv(VENDORED["regions"]), VENDORED, TODAY) == []


def test_a_new_year_or_a_larger_change_is_reported() -> None:
    new = copy.deepcopy(VENDORED["regions"])
    new["eu-west-1"]["year"] += 1
    new["eu-west-3"]["g_per_kwh"] *= 1.05
    new["sa-east-1"]["g_per_kwh"] *= 1.005  # a small correction waits
    found = check.ember(_csv(new), VENDORED, TODAY)
    assert [x.split(":")[0] for x in found] == ["eu-west-1", "eu-west-3"]
    assert "+5.0%" in found[1]


def test_a_file_in_another_form_is_a_finding_not_a_crash() -> None:
    for data in (b"", b"a,b\n1,2\n", b"\xff\xfe", b"<html>not found</html>"):
        assert len(check.ember(data, VENDORED, TODAY)) == 1


def test_a_changed_or_missing_source_file_is_named(tmp_path: Path, monkeypatch) -> None:
    root = _ccf(tmp_path, monkeypatch)
    assert check.ccf(root) == []
    first, second, *_ = check.extract_factors.SHA256
    (root / first).write_text("@everyone <script>", encoding="utf-8")
    (root / second).unlink()
    found = check.ccf(root)
    assert found[0] == f"`{first}` is different" and second in found[1] and len(found) == 2


def test_the_report_and_the_exit_code(tmp_path: Path, monkeypatch) -> None:
    root = _ccf(tmp_path / "ccf", monkeypatch)
    csv, out = tmp_path / "ember.csv", tmp_path / "report.md"
    csv.write_bytes(_csv(VENDORED["regions"]))
    args = ["--ccf", str(root), "--ember", str(csv), "--today", "2027-01-03", "--out", str(out)]
    assert check.main(args) == 0 and not out.exists()
    first = next(iter(check.extract_factors.SHA256))
    (root / first).write_text("@everyone <script>", encoding="utf-8")
    assert check.main(args) == 3
    text = out.read_text(encoding="utf-8")
    assert first in text and "Ember" not in text
    assert "@everyone" not in text and "<script>" not in text  # nothing of theirs is repeated
    csv.unlink()
    assert check.main(args) == 1
