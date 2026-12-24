"""`.emissiongate/config.yml`: strict, versioned, and only ever read as written (ADR-0033)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA, load_yaml
from emissiongate.core.consumer import MAX_BYTES, ConfigError, Gate, merge, parse, schema
from emissiongate.core.projects import Project

ROOT = Path(__file__).resolve().parents[2]
POLICY = load_yaml(PACKAGE_DATA / "policy.yaml")
SUPPRESSIONS = load_yaml(PACKAGE_DATA / "suppressions.yaml")


def config(body: str = ""):
    return parse(f"version: 1\n{body}".encode())


def merged(*bodies: str) -> tuple[dict, dict]:
    return merge(POLICY, SUPPRESSIONS, [config(b) for b in bodies], 0.5)


def test_a_file_changes_only_what_it_names() -> None:
    policy, suppressions = merged("gate: {ack_kg_co2e_yr: 500}")
    assert policy == POLICY | {"gate": POLICY["gate"] | {"ack_kg_co2e_yr": 500}}
    assert suppressions == SUPPRESSIONS
    assert merged("") == (POLICY, SUPPRESSIONS)


def test_the_repository_comes_after_the_organisation() -> None:
    org = "gate: {warn_kg_co2e_yr: 10, ack_kg_co2e_yr: 50}\nschedule_allowed_environments: [dev]"
    policy, _ = merged(org, "gate: {ack_kg_co2e_yr: 80}")
    assert (policy["gate"]["warn_kg_co2e_yr"], policy["gate"]["ack_kg_co2e_yr"]) == (10, 80)
    assert policy["schedule_allowed_environments"] == ["dev"]


def test_protection_only_grows() -> None:
    """A repository cannot drop a protected or a required tag (invariant 6)."""
    tag = "protected_tags: [{key: Tier, values: [gold], action: refuse}]\n"
    policy, _ = merged(tag + "required_tags: [CostCentre]", "required_tags: [Owner, Team]")
    assert policy["protected_tags"][: len(POLICY["protected_tags"])] == POLICY["protected_tags"]
    assert policy["protected_tags"][-1]["key"] == "Tier"
    assert policy["required_tags"] == ["Environment", "Owner", "CostCentre", "Team"]


def test_suppressions_are_added() -> None:
    entry = "suppressions: [{resource_id: web, intervention: '*', until: 2027-01-31, reason: x}]"
    _, suppressions = merged(entry)
    assert suppressions["suppressions"][0]["until"] == "2027-01-31"


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("gate: {ack_kg_co2e_yr: 5}", "version: Field required"),
        ("version: 2", "version: Input should be 1"),
        ("version: yes", "must be the number 1"),
        ("version: '1'", "version"),
        ("version: 1\ngate: {ack_kg_co2: 500}", "gate.ack_kg_co2: Extra inputs"),
        ("version: 1\ngates: {}", "gates: Extra inputs"),
        ("version: 1\ngate: {ack_kg_co2e_yr: '500'}", "gate.ack_kg_co2e_yr"),
        ("version: 1\ngate: {ack_kg_co2e_yr: .inf}", "'.inf' is not a plain number"),
        ("version: 1\ngate: {ack_kg_co2e_yr: .nan}", "'.nan' is not a plain number"),
        ("version: 1\ngate: {ack_kg_co2e_yr: -1}", "gate.ack_kg_co2e_yr"),
        ("version: 1\ngate: {ack_kg_co2e_yr: }", "gate.ack_kg_co2e_yr: it has no value"),
        ("version: 1\ngate:", "gate: it has no value"),
        ("version: 1\ngate: {not_evaluated_conclusion: success}", "not_evaluated_conclusion"),
        ("version: 1\ngate: {ack_label: 'a,b'}", "gate.ack_label"),
        ("version: 1\ngate: {assumed_schedule: ['0 8 1 * *', '0 9 * * *']}", "assumed_schedule"),
        ("version: 1\ngate: {assumed_utilisation_band: [0.9, 0.1]}", "must be the lower one"),
        ("version: 1\ngate: {assumed_utilisation_band: [0.5, 0.5]}", "must be the lower one"),
        ("version: 1\ngate: {ack_kg_co2e_yr: 0250}", "line 2: '0250' is not a plain number"),
        ("version: 1\ngate: {ack_kg_co2e_yr: 4:10}", "'4:10' is not a plain number"),
        ("version: 1\ngate: {ack_kg_co2e_yr: 1_000}", "'1_000' is not a plain number"),
        ("version: 1\ngate: {ack_kg_co2e_yr: 0x10}", "'0x10' is not a plain number"),
        ("version: 1\ngate: {ack_kg_co2e_yr: 1.0e999}", "gate.ack_kg_co2e_yr"),
        ("version: 1\nsuppressions: [{until: 2027-02-30}]", "a value that does not exist"),
        ("version: !!int abc", "not a plain number"),
        ("version: !!bool x", "not valid YAML"),
        ("version: !!timestamp x", "not valid YAML"),
        ("? [a, b]\n: 1", "not valid YAML"),
        ("version: 1\n<<: {gate: {}}", "not valid YAML"),
        ("version: 1\nprotected_tags: [{key: A, values: [b], action: allow}]", "action"),
        ("version: 1\nversion: 1", "names 'version' twice"),
        ("version: 1\ngate: {max_suggestions: 1, max_suggestions: 9}", "twice"),
        ("a: &x 1\nversion: *x", "alias"),
        ("version: 1\ngate: !!python/object:os.system {}", "not valid YAML"),
        ("version: [1", "not valid YAML"),
        ("- version", "not a mapping"),
        ("", "not a mapping"),
    ],
)
def test_anything_unclear_is_refused(text: str, why: str) -> None:
    with pytest.raises(ConfigError, match=why):
        parse(text.encode())


def test_a_very_large_file_is_refused() -> None:
    with pytest.raises(ConfigError, match="larger than 256 KiB"):
        parse(b"version: 1\n#" + b"x" * MAX_BYTES)


def test_not_utf8_is_refused() -> None:
    with pytest.raises(ConfigError, match="UTF-8"):
        parse(b"version: 1 # \xff")


@pytest.mark.parametrize(
    ("bodies", "why"),
    [
        (["gate: {warn_kg_co2e_yr: 200}"], "is above gate.ack_kg_co2e_yr"),
        (["gate: {assumed_utilisation_band: [0.6, 0.9]}"], "must contain the assumed CPU load"),
        (["gate: {assumed_gpu_utilisation: 0.95}"], "must contain the assumed GPU load"),
    ],
)
def test_values_that_do_not_fit_together_are_refused(bodies: list[str], why: str) -> None:
    with pytest.raises(ConfigError, match=why):
        merged(*bodies)


def test_the_shipped_schema_is_the_one_the_code_enforces() -> None:
    shipped = (PACKAGE_DATA / "config.schema.json").read_text(encoding="utf-8")
    assert shipped == schema(), "run `emissiongate config schema > .../config.schema.json`"
    doc = json.loads(shipped)
    assert doc["additionalProperties"] is False and doc["required"] == ["version"]
    assert all(d["additionalProperties"] is False for d in doc["$defs"].values())
    assert "null" not in shipped


def _cli(*args: str) -> tuple[int, str]:
    r = CliRunner().invoke(app, ["config", *args])
    return r.exit_code, " ".join(r.output.split())


def test_validate_shows_the_settings_in_force(tmp_path: Path) -> None:
    (tmp_path / "org").mkdir()
    (tmp_path / "org" / "config.yml").write_text("version: 1\ngate: {warn_kg_co2e_yr: 7}\n")
    path = tmp_path / "config.yml"
    path.write_text("version: 1\ngate: {ack_kg_co2e_yr: 300}\n")
    code, out = _cli("validate", str(path), "--org-config", str(tmp_path / "org"))
    assert code == 0 and "warn_kg_co2e_yr: 7" in out and "ack_kg_co2e_yr: 300" in out


@pytest.mark.parametrize("name", ["policy.yaml", "suppressions.yaml", "config.yaml"])
def test_validate_also_looks_beside_the_file(tmp_path: Path, name: str) -> None:
    (tmp_path / "config.yml").write_text("version: 1\n")
    (tmp_path / name).write_text("version: 1\n")
    code, out = _cli("validate", str(tmp_path / "config.yml"))
    assert code == 2 and name in out


@pytest.mark.parametrize(
    ("name", "text", "why"),
    [
        ("config.yml", "version: 1\ngate: {ack: 1}", "gate.ack: Extra inputs"),
        ("config.yaml", "version: 1", "only a file named config.yml"),
        (None, "", "no such file"),
    ],
)
def test_validate_refuses_what_the_gate_refuses(tmp_path: Path, name, text: str, why: str) -> None:
    if name:
        (tmp_path / name).write_text(text)
    code, out = _cli("validate", str(tmp_path / (name or "config.yml")))
    assert code == 2 and why in out


def test_schema_command_prints_the_schema() -> None:
    assert CliRunner().invoke(app, ["config", "schema"]).output == schema()


def test_the_documented_example_is_valid_and_the_defaults_are_the_packages() -> None:
    doc = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    example = doc.split("```yaml\n")[1].split("```")[0]
    gate = merged(example.split("version: 1\n")[1])[0]["gate"]
    assert (gate["warn_kg_co2e_yr"], gate["ack_kg_co2e_yr"]) == (50, 250)
    default = load_yaml(PACKAGE_DATA / "policy.yaml")["gate"]
    assert default["assumed_schedule"] == ["0 8 * * MON-FRI", "0 20 * * MON-FRI"]
    rows = {r.split("`")[1]: r.rsplit("|", 2)[1].strip() for r in doc.splitlines() if "| `" in r}
    documented = {k.removeprefix("gate."): v for k, v in rows.items() if k.startswith("gate.")}
    assert set(documented) == set(Gate.model_fields)
    for key in ("warn_kg_co2e_yr", "ack_kg_co2e_yr", "assumed_gpu_utilisation", "max_suggestions"):
        assert float(documented[key]) == default[key]


def test_projects_are_read() -> None:
    body = """projects:
  - dir: .
  - {dir: apps/web/, workspace: prod, var_files: [prod.tfvars, ../common.tfvars]}
  - {dir: apps/web, name: web test, workspace: test}
"""
    assert [p.project() for p in config(body).projects] == [
        Project("", "."),
        Project(
            "apps/web", "apps/web (prod)", "prod", ("apps/web/prod.tfvars", "apps/common.tfvars")
        ),
        Project("apps/web", "web test", "test"),
    ]
    assert config("").projects == []


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("[{dir: ../other}]", "inside the repository"),
        ("[{dir: a/../../other}]", "inside the repository"),
        ("[{dir: /etc}]", "inside the repository"),
        ("[{dir: 'C:/x'}]", "inside the repository"),
        ("[{dir: 'a\\\\b'}]", "inside the repository"),
        ("[{dir: a, var_files: [../../x.tfvars]}]", "inside the repository"),
        ("[{dir: a, var_files: [secrets.txt]}]", "not a .tfvars"),
        ("[{dir: a}, {dir: ./a/}]", "two have the name"),
        ("[{dir: a}, {dir: b, name: a}]", "two have the name"),
        ("[{dir: a/b}, {dir: a-b}]", "two have the name"),  # one plan file for both
        ("[{dir: a, workspace: '-x'}]", "workspace"),
        ("[{dir: a, workspace: '../x'}]", "workspace"),
        ("[{dir: a, name: 'a`b'}]", "name"),
        ("[{dir: a, name: '<b>'}]", "name"),
        ("[{name: a}]", "dir"),
        ("[{dir: a, varfiles: []}]", "varfiles"),
    ],
)
def test_a_project_that_is_unclear_is_refused(body: str, why: str) -> None:
    with pytest.raises(ConfigError, match=why):
        config(f"projects: {body}")
