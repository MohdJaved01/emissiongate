"""What looks for known weaknesses, and how one is accepted for a while (ADR-0055, ADR-0056)."""

from __future__ import annotations

import copy
import importlib.metadata
import json
import re
import runpy
from datetime import date
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
VULN = runpy.run_path(str(ROOT / "scripts" / "check_vulnerabilities.py"))
TOOLS = runpy.run_path(str(ROOT / "scripts" / "check_tool_versions.py"))
Unusable = VULN["Unusable"]
TODAY = date(2027, 1, 10)
EXCEPTION = {
    "id": "GHSA-aaaa",
    "package": "lib",
    "severity": "High",
    "status": "contained",
    "found": "2027-01-01",
    "until": "2027-02-01",
    "reason": "It needs a network, and the process that has it runs without one.",
}


def _match(severity: str = "High", state: str = "fixed", **more: object) -> dict:
    vulnerability = {
        "id": "GHSA-aaaa",
        "severity": severity,
        "fix": {"versions": ["1.2"] if state == "fixed" else [], "state": state},
    }
    artifact = {"name": "lib", "version": "1.1", "locations": [{"path": "/usr/local/bin/tofu"}]}
    return {
        "vulnerability": vulnerability,
        "relatedVulnerabilities": [],
        "artifact": artifact,
    } | more


def _run(tmp_path: Path, found: list, exceptions: list, capsys, today: date = TODAY):
    report, accepted = tmp_path / "grype.json", tmp_path / "accepted.json"
    report.write_text(json.dumps({"descriptor": {"name": "grype"}, "matches": found}))
    accepted.write_text(json.dumps({"accepted": exceptions}))
    code = VULN["main"]([str(report), "--accepted", str(accepted), "--today", today.isoformat()])
    return code, capsys.readouterr().out


@pytest.mark.parametrize("severity", ["High", "Critical"])
def test_what_has_a_fix_fails_and_what_has_none_is_listed(tmp_path, capsys, severity) -> None:
    code, shown = _run(tmp_path, [_match(severity)], [], capsys)
    assert code == 1 and f"{severity}: GHSA-aaaa in lib 1.1" in shown
    for state in ("not-fixed", "wont-fix", "unknown"):
        code, shown = _run(tmp_path, [_match(severity, state)], [], capsys)
        assert code == 0 and "nobody has a fix yet: 1" in shown


def test_an_exception_ends(tmp_path, capsys) -> None:
    code, shown = _run(tmp_path, [_match()], [EXCEPTION], capsys)
    assert code == 0 and EXCEPTION["reason"] in shown
    assert _run(tmp_path, [_match()], [EXCEPTION], capsys, date(2027, 2, 1))[0] == 0
    code, shown = _run(tmp_path, [_match()], [EXCEPTION], capsys, date(2027, 2, 2))
    assert code == 1 and "accepted only until 2027-02-01" in shown


def test_an_exception_is_for_one_package_and_not_for_something_worse(tmp_path, capsys) -> None:
    other = _match(artifact={"name": "other", "version": "1.1", "locations": []})
    assert _run(tmp_path, [_match(), other], [EXCEPTION], capsys)[0] == 1
    code, shown = _run(tmp_path, [_match("Critical")], [EXCEPTION], capsys)
    assert code == 1 and "is Critical now" in shown


def test_an_exception_works_by_another_name_of_the_same_vulnerability(tmp_path, capsys) -> None:
    renamed = _match(relatedVulnerabilities=[{"id": "CVE-2027-1"}])
    assert _run(tmp_path, [renamed], [EXCEPTION | {"id": "CVE-2027-1"}], capsys)[0] == 0


def test_an_exception_that_is_not_needed_is_named(tmp_path, capsys) -> None:
    code, shown = _run(tmp_path, [], [EXCEPTION], capsys)
    assert code == 0 and "remove the exception: GHSA-aaaa in lib" in shown


@pytest.mark.parametrize(
    "change",
    [
        {"until": "2027-06-01"},  # longer than any exception may be
        {"until": "2026-12-01"},
        {"until": "next year"},
        {"status": "fix", "until": "2027-02-01"},  # 31 days; our target for a high one is 30
        {"status": "fix", "severity": "Critical", "until": "2027-01-09"},
        {"status": "ignored"},
        {"severity": "Low"},
        {"reason": "false positive"},
        {"until": None},
        {"note": "one key too many"},
    ],
)
def test_an_unclear_exception_is_refused(tmp_path, capsys, change: dict) -> None:
    assert _run(tmp_path, [], [EXCEPTION | change], capsys)[0] == 2
    assert _run(tmp_path, [], [EXCEPTION, EXCEPTION], capsys)[0] == 2


@pytest.mark.parametrize("damage", ["severity", "fix", "matches", "tool", "text"])
def test_a_report_it_cannot_read_is_no_pass(tmp_path, capsys, damage: str) -> None:
    doc: dict = {"descriptor": {"name": "grype"}, "matches": [copy.deepcopy(_match())]}
    if damage == "severity":
        doc["matches"][0]["vulnerability"]["severity"] = "Catastrophic"
    elif damage == "fix":
        del doc["matches"][0]["vulnerability"]["fix"]
    elif damage == "matches":
        del doc["matches"]
    elif damage == "tool":
        doc["descriptor"]["name"] = "another"
    report = tmp_path / "r.json"
    report.write_text("not json" if damage == "text" else json.dumps(doc))
    assert VULN["main"]([str(report), "--today", "2027-01-10"]) == 2


def test_our_own_exceptions_can_be_read() -> None:
    doc = json.loads(VULN["ACCEPTED"].read_text(encoding="utf-8"))
    assert len(VULN["accepted"](doc)) == len(doc["accepted"])


# --- the tools that find them -------------------------------------------------------------------


def _security() -> dict:
    return yaml.safe_load((WORKFLOWS / "security.yml").read_text(encoding="utf-8"))


def test_every_scan_runs_each_week_and_can_fail() -> None:
    wf = _security()
    assert wf[True]["schedule"] and "pull_request" in wf[True]  # YAML 1.1 reads `on` as True
    for name in ("dependencies", "secrets"):
        steps = wf["jobs"][name]["steps"]
        assert any("negative control" in s.get("name", "") for s in steps), name
    text = (WORKFLOWS / "security.yml").read_text(encoding="utf-8")
    assert "continue-on-error" not in text and "|| true" not in text


def test_an_image_is_scanned_before_it_is_pushed() -> None:
    wf = yaml.safe_load((WORKFLOWS / "image.yml").read_text(encoding="utf-8"))
    runs = [s.get("run", "") for s in wf["jobs"]["build"]["steps"]]
    (scan,) = [i for i, r in enumerate(runs) if "scan_image.sh docker:emissiongate:ci" in r]
    (push,) = [i for i, r in enumerate(runs) if "docker push" in r]
    assert scan < push


def test_every_downloaded_tool_is_checked_by_hash() -> None:
    text = (ROOT / "scripts" / "scan_tools.sh").read_text(encoding="utf-8")
    calls = re.findall(r'get "(https://[^"]+)" \\\n\s+([0-9a-f]{64}) ', text)
    assert len(calls) == text.count('get "https://') == 4
    assert "sha256sum --check" in text and "latest" not in text


def test_the_versions_of_pinned_tools_are_found_and_compared() -> None:
    assert set(TOOLS["pinned"]()) == set(TOOLS["PINNED"])
    newer = TOOLS["newer"]
    assert newer("1.9.0", "v1.10.0") == "1.10.0"
    assert newer("1.10.0", "v1.9.9") is None and newer("1.2.3", "v1.2.3") is None
    for tag in ("latest", "v1", "v1.2.3-rc1", "v1.2.3](https://evil.example"):
        with pytest.raises(ValueError):
            newer("1.0.0", tag)


# --- licences (E7: no strong copyleft in what we ship) ----------------------------------------

ALLOWED = {
    *("0BSD", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "CC0-1.0", "ISC", "MIT", "MIT-0"),
    *("MPL-2.0", "PSF-2.0", "Zlib"),
}
# What packages without an SPDX expression say, exactly, and what it means.
MEANS = {
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD-3-Clause",
    "BSD": "BSD-3-Clause",
    "ISC License (ISCL)": "ISC",
    "ISC License": "ISC",
    "MIT License": "MIT",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
}
# Not on the list, and shipped all the same: each one is a decision with its reason.
LICENCE_EXCEPTIONS = {
    "pycountry": "LGPL-2.1-only",  # ADR-0056: unmodified, only imported, comes with codecarbon
}


def _licences(meta: importlib.metadata.PackageMetadata) -> set[str]:
    """Every licence that applies, or the text as it is if nobody can say what it means."""
    if expression := meta.get("License-Expression"):
        parts = [{x.strip(" ()") for x in part.split(" OR ")} for part in expression.split(" AND ")]
        # Of alternatives we may choose; what is left must be allowed.
        return {min(p & ALLOWED) if p & ALLOWED else " OR ".join(sorted(p)) for p in parts}
    classified = [
        c.split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::")
    ]
    said = classified or [(meta.get("License") or "nothing").splitlines()[0]]
    return {MEANS.get(x, x) for x in said}


def _shipped() -> list[Requirement]:
    text = (ROOT / "requirements" / "runtime.txt").read_text(encoding="utf-8")
    return [Requirement(x.strip(" \\")) for x in re.findall(r"(?m)^[a-zA-Z0-9].*$", text)]


def test_every_shipped_package_has_an_allowed_licence() -> None:
    seen, bad = 0, {}
    for r in _shipped():
        if r.marker and not r.marker.evaluate():
            continue  # another system's; the CI job for the image and this one are both Linux
        seen += 1
        found = _licences(importlib.metadata.metadata(r.name))
        if not found <= ALLOWED and found != {LICENCE_EXCEPTIONS.get(r.name)}:
            bad[r.name] = found
    assert seen > 40 and bad == {}


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ("License-Expression: MIT AND GPL-3.0-only", False),
        ("License-Expression: GPL-2.0-only OR MIT", True),
        ("License-Expression: LGPL-3.0-or-later", False),
        ("License: BUSL-1.1", False),
        ("Classifier: License :: OSI Approved :: GNU Affero General Public License v3", False),
        ("Name: silent", False),
        ("License: MIT", True),
    ],
)
def test_a_licence_that_is_not_on_the_list_is_seen(headers: str, allowed: bool) -> None:
    from email import message_from_string

    assert (_licences(message_from_string(headers)) <= ALLOWED) is allowed  # type: ignore[arg-type]


def test_a_licence_exception_is_still_needed_and_declared() -> None:
    names = {r.name for r in _shipped()}
    third_party = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
    for name, licence in LICENCE_EXCEPTIONS.items():
        assert name in names and f"| {name}" in third_party
        assert _licences(importlib.metadata.metadata(name)) == {licence}
