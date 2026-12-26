"""`emissiongate policy`: the reference policies do what they say (ADR-0047)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA, load_yaml
from emissiongate.core import policytest
from emissiongate.core.consumer import ConfigError, schema
from emissiongate.core.policy import Policy

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "policies"


def _cli(*args: str) -> tuple[int, str]:
    r = CliRunner().invoke(app, ["policy", *args])
    return r.exit_code, " ".join(r.output.split())


@pytest.mark.parametrize(
    ("folder", "option"),
    [("one-person", "--config"), ("team", "--config"), ("organisation", "--org-config")],
)
def test_the_reference_policies_do_what_they_say(folder: str, option: str) -> None:
    here = EXAMPLES / folder
    code, out = _cli("test", str(here / "tests.yml"), option, str(here / "config.yml"))
    assert code == 0, out
    assert " 0 failed" in out and "ok " in out


def test_every_reference_policy_is_tested() -> None:
    assert {p.name for p in EXAMPLES.iterdir() if p.is_dir()} == {
        "one-person",
        "team",
        "organisation",
    }


def test_a_repository_under_the_reference_organisation(tmp_path: Path) -> None:
    own = tmp_path / "config.yml"
    own.write_bytes((EXAMPLES / "organisation" / "repository.yml").read_bytes())
    cases = tmp_path / "tests.yml"
    cases.write_text(
        "version: 1\ncases:\n"
        "  - {name: a, changes: [{environment: dev, kg_co2e_yr: 390}], "
        "expect: {status: pass_with_warning}}\n"
        "  - {name: b, changes: [{environment: prod, kg_co2e_yr: 60}], "
        "expect: {status: ack_required}}\n",
        encoding="utf-8",
    )
    org = str(EXAMPLES / "organisation")
    code, out = _cli("test", str(cases), "--config", str(own), "--org-config", org)
    assert code == 0, out
    own.write_text("version: 1\ngate: {ack_kg_co2e_yr: 501}\n", encoding="utf-8")
    code, out = _cli("test", str(cases), "--config", str(own), "--org-config", org)
    assert code == 2 and "the organisation allows up to 500" in out


def _outcome(case: str) -> tuple[str, ...]:
    cases = policytest.parse(f"version: 1\ncases:\n  - {case}\n".encode())
    policy = Policy.from_docs(
        load_yaml(PACKAGE_DATA / "policy.yaml"), load_yaml(PACKAGE_DATA / "suppressions.yaml")
    )
    (found,) = policytest.run(cases, policy, date(2026, 12, 26))
    return found.wrong


@pytest.mark.parametrize(
    ("case", "wrong"),
    [
        (
            "{name: a, changes: [{environment: dev, kg_co2e_yr: 150}], expect: {status: pass}}",
            ("status is ack_required, not pass",),
        ),
        (
            "{name: a, author: x, changes: [{environment: prod, kg_co2e_yr: 150}], "
            "accepted: {by: x, reason: long enough}, expect: {check: success}}",
            ("check is failure, not success (someone other than the author must accept it)",),
        ),
        (
            "{name: a, tags: {Environment: dev}, expect: {suggestions: [schedule]}}",
            ("suggestions are [] (missing-tag:Owner)",),
        ),
        ("{name: a, changes: [], expect: {status: pass}}", ()),
    ],
)
def test_a_case_that_comes_out_otherwise_says_how(case: str, wrong: tuple[str, ...]) -> None:
    assert _outcome(case) == wrong


@pytest.mark.parametrize(
    ("case", "why"),
    [
        ("{name: a, expect: {status: pass}}", "has `changes` or `tags`"),
        ("{name: a, changes: [], tags: {}, expect: {status: pass}}", "not both"),
        ("{name: a, changes: [], expect: {suggestions: []}}", "expect `status` or `check`"),
        ("{name: a, tags: {}, expect: {status: pass}}", "`suggestions` of tags"),
        ("{name: a, changes: [], expect: {status: passes}}", "expect.status"),
        ("{name: a, changes: [{kg: 1}], expect: {status: pass}}", "changes.0.kg: Extra"),
    ],
)
def test_a_case_that_asks_nothing_is_refused(case: str, why: str) -> None:
    with pytest.raises(ConfigError, match=why):
        _outcome(case)


def test_a_failed_case_fails_the_command(tmp_path: Path) -> None:
    cases = tmp_path / "t.yml"
    cases.write_text("version: 1\ncases:\n  - {name: a, changes: [], expect: {status: accepted}}\n")
    code, out = _cli("test", str(cases))
    assert code == 1 and "FAIL a" in out and "1 cases, 1 failed" in out
    assert _cli("test", str(tmp_path / "none.yml"))[0] == 2


@pytest.mark.parametrize("name", ["policy.yaml", "suppressions.yaml"])
def test_the_packages_own_files_are_valid(name: str) -> None:
    assert _cli("validate", str(PACKAGE_DATA / name))[0] == 0


def test_validate_refuses_and_says_what(tmp_path: Path) -> None:
    whole = (PACKAGE_DATA / "policy.yaml").read_text(encoding="utf-8")
    path = tmp_path / "policy.yaml"
    path.write_text(
        whole.replace("advisory_only: [region_shift, decommission]", "advisory_only: []"),
        encoding="utf-8",
    )
    code, out = _cli("validate", str(path))
    assert code == 2 and "always advisory" in out
    path = tmp_path / "suppressions.yaml"
    path.write_text(
        "version: 1\nsuppressions:\n  - {resource_id: r, intervention: '*', owner: web, "
        "reason: x, until: 2026-01-01}\n"
    )
    code, out = _cli("validate", str(path))
    assert code == 0 and "expired on 2026-01-01: every suggestion for r (owner: web)" in out


@pytest.mark.parametrize("kind", ["config", "policy", "suppressions"])
def test_each_file_has_a_published_schema(kind: str) -> None:
    shipped = (PACKAGE_DATA / f"{kind}.schema.json").read_text(encoding="utf-8")
    assert shipped == schema(kind)
    assert CliRunner().invoke(app, ["policy", "schema", kind]).output == shipped
