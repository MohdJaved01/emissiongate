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
egrid = check.extract_egrid
TODAY = dt.date(2027, 1, 3)
VENDORED = json.loads(grid.OUTPUT.read_text(encoding="utf-8"))
EPA = json.loads(egrid.OUTPUT.read_text(encoding="utf-8"))


def _csv(regions: dict) -> bytes:
    lines = [f"Area,ISO 3 code,Year,Electricity source,{grid.INTENSITY}"]
    rows = {grid.COUNTRY[r]: v for r, v in regions.items()}
    lines += [
        f"{v['area']},{iso},{v['year']},Total generation,{v['g_per_kwh']}"
        for iso, v in rows.items()
    ]
    return "\n".join(lines).encode()


def _epa(**changed: object) -> bytes:
    """EPA's file with only what is read, and `changed` in the part of the grid of Virginia."""
    features = [{"type": "Feature", "properties": {"type": "US"}}]
    for r in EPA["regions"].values():
        name, _, full = r["area"].partition(", ")
        rate = {"value": r["lb_per_mwh"], "display": "x", "units": "lb/MWh"}
        part = {"name": name, "fullName": full, "dataYear": r["year"]}
        if name == "SRVC":
            rate |= {k: v for k, v in changed.items() if k in rate}
            part |= {k: v for k, v in changed.items() if k in part}
        part["emissionFactor"] = {"co2eEmissionRate": rate}
        features.append({"type": "Feature", "properties": part})
    return json.dumps({"features": features}).encode()


def test_epas_file_gives_the_values_that_are_vendored() -> None:
    made = egrid.extract(_epa())
    assert made["regions"] == EPA["regions"]
    assert made["excluded_regions"] == EPA["excluded_regions"]
    assert EPA["_provenance"]["sha256"] == egrid.SHA256
    assert EPA["_provenance"]["commit"] == egrid.COMMIT
    # The two files together say something about every region of the first source.
    assert set(EPA["regions"]) | set(EPA["excluded_regions"]) == set(grid.EXCLUDED)


@pytest.mark.parametrize(
    "changed",
    [
        {"units": "kg/MWh"},
        {"value": "596"},
        {"value": True},
        {"value": -1.0},
        {"value": float("nan")},
        {"value": 1e9},
        {"dataYear": "2023"},
        {"dataYear": 2024},  # only one of them
        {"name": "RFCW"},  # there twice, and Virginia's is not there
        {"name": "OTHER"},
        {"fullName": None},
    ],
)
def test_a_file_of_epa_in_another_form_is_refused(changed: dict) -> None:
    with pytest.raises(egrid.ExtractError):
        egrid.extract(_epa(**changed))
    assert len(check.egrid(_epa(**changed), EPA)) == 1


def test_only_epas_own_file_is_extracted(tmp_path: Path) -> None:
    other = tmp_path / "subregion.json"
    other.write_bytes(_epa())
    assert egrid.main([str(other), "--check"]) == 1  # right values, but not the pinned file


def test_a_new_edition_of_egrid_is_reported() -> None:
    assert check.egrid(_epa(), EPA) == []
    assert check.egrid(_epa(value=600.0), EPA) == [
        "us-east-1: 596.3 lb/MWh (2023) is now 600.0 (2023)"
    ]
    for data in (b"", b"[]", b"{}", b"<html>not found</html>", b'{"features": [1]}'):
        assert len(check.egrid(data, EPA)) == 1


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
    epa = tmp_path / "egrid.json"
    epa.write_bytes(_epa())
    args = ["--ccf", str(root), "--ember", str(csv), "--egrid", str(epa)]
    args += ["--today", "2027-01-03", "--out", str(out)]
    assert check.main(args) == 0 and not out.exists()
    first = next(iter(check.extract_factors.SHA256))
    (root / first).write_text("@everyone <script>", encoding="utf-8")
    assert check.main(args) == 3
    text = out.read_text(encoding="utf-8")
    assert first in text and "Ember" not in text and "eGRID" not in text
    assert "@everyone" not in text and "<script>" not in text  # nothing of theirs is repeated
    epa.unlink()  # a finding, not a failure
    assert check.main(args) == 3 and "eGRID" in out.read_text(encoding="utf-8")
    csv.unlink()
    assert check.main(args) == 1
