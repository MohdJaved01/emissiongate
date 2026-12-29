"""`.emissiongate/config.yml`: strict, versioned, and only ever read as written (ADR-0033)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA, load_yaml
from emissiongate.core import consumer
from emissiongate.core.consumer import MAX_BYTES, ConfigError, Gate, merge, parse, schema
from emissiongate.core.projects import Project

ROOT = Path(__file__).resolve().parents[2]
POLICY = load_yaml(PACKAGE_DATA / "policy.yaml")
SUPPRESSIONS = load_yaml(PACKAGE_DATA / "suppressions.yaml")


def config(body: str = ""):
    return parse(f"version: 1\n{body}".encode())


def merged(*bodies: str) -> tuple[dict, dict]:
    """One file is the repository's; of two, the first is the organisation's."""
    *org, own = [config(b) for b in bodies]
    return merge(POLICY, SUPPRESSIONS, org[0] if org else None, own, 0.5)


def test_a_file_changes_only_what_it_names() -> None:
    policy, suppressions = merged("gate: {ack_kg_co2e_yr: 500}")
    assert policy == POLICY | {"gate": POLICY["gate"] | {"ack_kg_co2e_yr": 500}}
    assert suppressions == SUPPRESSIONS
    assert merged("") == (POLICY, SUPPRESSIONS)


def test_the_repository_comes_after_the_organisation() -> None:
    org = "gate: {warn_kg_co2e_yr: 10, ack_kg_co2e_yr: 50}\nschedule_allowed_environments: [dev]"
    policy, _ = merged(org, "gate: {ack_kg_co2e_yr: 40}")
    assert (policy["gate"]["warn_kg_co2e_yr"], policy["gate"]["ack_kg_co2e_yr"]) == (10, 40)
    assert policy["schedule_allowed_environments"] == ["dev"]


def test_protection_only_grows() -> None:
    """A repository cannot drop a protected or a required tag (invariant 6)."""
    tag = "protected_tags: [{key: Tier, values: [gold], action: refuse}]\n"
    policy, _ = merged(tag + "required_tags: [CostCentre]", "required_tags: [Owner, Team]")
    assert policy["protected_tags"][: len(POLICY["protected_tags"])] == POLICY["protected_tags"]
    assert policy["protected_tags"][-1]["key"] == "Tier"
    assert policy["required_tags"] == ["Environment", "Owner", "CostCentre", "Team"]


ORG = """gate: {warn_kg_co2e_yr: 10, ack_kg_co2e_yr: 50, ack_label: ours, min_coverage: 0.5,
  assumed_gpu_utilisation: 0.6, assumed_utilisation_band: [0.2, 0.8]}
schedule_allowed_environments: [dev, test]"""


@pytest.mark.parametrize(
    ("own", "why"),
    [
        ("gate: {ack_kg_co2e_yr: 50.1}", "ack_kg_co2e_yr is 50.1, and the organisation allows up"),
        ("gate: {warn_kg_co2e_yr: 11}", "the organisation allows up to 10"),
        ("gate: {not_evaluated_conclusion: neutral}", "only the organisation can make it neutral"),
        ("gate: {min_coverage: 0.4}", "min_coverage is 0.4, below the 0.5 in force"),
        ("gate: {assumed_gpu_utilisation: 0.5}", "below the 0.6 in force"),
        ("gate: {assumed_utilisation_band: [0.1, 0.9]}", "band is set by the organisation"),
        ("gate: {ack_label: mine}", "ack_label is set by the organisation"),
        ("gate: {break_glass: {users: [me]}}", "break_glass belongs to the organisation"),
        (
            "gate: {rules: [{name: production, environments: [x], ack_kg_co2e_yr: 9}]}",
            "'production' exists already",
        ),
        ("schedule_allowed_environments: [dev, prod]", "'prod' is not in the organisation's"),
        ("limits: {ack_kg_co2e_yr: 900}", "belongs in an organisation's"),
    ],
)
def test_a_repository_cannot_loosen_what_its_organisation_set(own: str, why: str) -> None:
    with pytest.raises(ConfigError, match=why):
        merged(ORG, own)


def test_a_repository_can_be_stricter_than_its_organisation() -> None:
    own = """gate: {warn_kg_co2e_yr: 1, ack_kg_co2e_yr: 2, ack_label: ours, min_coverage: 1,
  not_evaluated_conclusion: failure, assumed_gpu_utilisation: 0.7,
  approval: {separation_of_duties: true, min_reason_chars: 3},
  rules: [{name: net, paths: [net/], ack_kg_co2e_yr: 1}]}
schedule_allowed_environments: [dev]"""
    policy, _ = merged(ORG, own)
    gate = policy["gate"]
    assert (gate["ack_kg_co2e_yr"], gate["min_coverage"]) == (2, 1)
    assert gate["approval"] == {"separation_of_duties": True, "min_reason_chars": 10}  # the longer
    assert [r["name"] for r in gate["rules"]] == ["production", "net"]
    assert gate["rules"][1]["paths"] == ["net"]
    assert policy["schedule_allowed_environments"] == ["dev"]


def test_an_organisation_can_leave_room() -> None:
    org = ORG + "\nlimits: {ack_kg_co2e_yr: 500}"
    assert merged(org, "gate: {ack_kg_co2e_yr: 500}")[0]["gate"]["ack_kg_co2e_yr"] == 500
    with pytest.raises(ConfigError, match="allows up to 500"):
        merged(org, "gate: {ack_kg_co2e_yr: 501}")
    with pytest.raises(ConfigError, match=r"limits\.ack_kg_co2e_yr is below"):
        merged(ORG + "\nlimits: {ack_kg_co2e_yr: 49}", "")
    with pytest.raises(ConfigError, match="below the 100 in force"):  # the package's
        merged("limits: {ack_kg_co2e_yr: 50}", "")


@pytest.mark.parametrize("path", ["envs/prod/**", "envs/*", "envs/prod?", "envs/[ab]"])
def test_a_rule_that_could_never_match_is_refused(path: str) -> None:
    with pytest.raises(ConfigError, match="not a pattern"):
        config(f"gate: {{rules: [{{name: x, paths: ['{path}'], ack_kg_co2e_yr: 0}}]}}")
    with pytest.raises(ConfigError, match="it is empty"):
        config("gate: {rules: [{name: x, environments: [' '], ack_kg_co2e_yr: 0}]}")
    said = config("gate: {rules: [{name: x, environments: ['prod '], ack_kg_co2e_yr: 0}]}")
    assert said.gate.rules[0].environments == ["prod"]  # as the tag is read


def test_separation_of_duties_stays_once_it_is_asked() -> None:
    org = "gate: {approval: {separation_of_duties: true}}"
    policy, _ = merged(org, "gate: {approval: {separation_of_duties: false}}")
    assert policy["gate"]["approval"]["separation_of_duties"] is True


def test_a_second_group_of_approvers_needs_a_rule() -> None:
    org = "gate: {approval: {approvers: {teams: [leads]}}}"
    with pytest.raises(ConfigError, match="approvers is set already"):
        merged(org, "gate: {approval: {approvers: {users: [me]}}}")


def test_a_repository_on_its_own_can_replace_the_packages_rule() -> None:
    """One person cannot accept as someone else, so whoever works alone switches it off."""
    own = "gate: {rules: [{name: production, environments: [prod], ack_kg_co2e_yr: 20}]}"
    (rule,) = merged(own)[0]["gate"]["rules"]
    assert "approval" not in rule and rule["ack_kg_co2e_yr"] == 20


def test_suppressions_are_added() -> None:
    entry = (
        "suppressions: [{resource_id: web, intervention: '*', until: 2027-01-31, owner: a, "
        "reason: x}]"
    )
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
        ("version: 1\ngate: {min_coverage: 1.1}", "gate.min_coverage"),
        ("version: 1\ngate: {rules: [{name: a, ack_kg_co2e_yr: 1}]}", "`environments` or `paths`"),
        ("version: 1\ngate: {rules: [{name: a, paths: [x]}]}", "a threshold or an `approval`"),
        ("version: 1\ngate: {rules: [{name: a, paths: [../x], approval: {}}]}", "inside the"),
        (
            "version: 1\ngate: {rules: [{name: a, paths: [x], approval: {}}, "
            "{name: a, paths: [y], approval: {}}]}",
            "two have the name 'a'",
        ),
        ("version: 1\ngate: {approval: {approvers: {}}}", "it names nobody"),
        ("version: 1\ngate: {approval: {approvers: {teams: ['org/team']}}}", "teams.0"),
        ("version: 1\ngate: {approval: {ticket: OPS}}", "ticket"),
        ("version: 1\ngate: {approval: {ticket: 'OPS-[0-9]+#'}}", "ticket"),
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


RENAMES = (
    consumer.Renamed("gate.suggestions", "gate.max_suggestions", "0.9"),
    consumer.Renamed("tags_required", "required_tags", "0.9"),
)


def test_a_key_with_a_new_name_is_read_and_reported(monkeypatch, tmp_path: Path) -> None:
    """ADR-0021: one minor release warns before a name goes."""
    monkeypatch.setattr(consumer, "RENAMED", RENAMES)
    raw = b"version: 1\ngate: {suggestions: 5, warn_kg_co2e_yr: 7}\ntags_required: [owner]\n"
    found, old = consumer.read(raw)
    assert found.gate.max_suggestions == 5 and found.gate.warn_kg_co2e_yr == 7
    assert found.required_tags == ["owner"]
    assert old == (
        "gate.suggestions is now gate.max_suggestions; version 0.9 will refuse the old name",
        "tags_required is now required_tags; version 0.9 will refuse the old name",
    )
    file = tmp_path / "config.yml"
    file.write_bytes(raw)
    done = CliRunner().invoke(app, ["config", "validate", str(file)])
    assert done.exit_code == 0 and "to change: gate.suggestions" in done.output


@pytest.mark.parametrize(
    "body",
    [
        "gate: {suggestions: 5, max_suggestions: 1}",  # which one is meant?
        "gate: {suggestions: 500}",  # as strict as with the new name
        "gate: [suggestions]",
    ],
)
def test_an_old_name_hides_no_mistake(monkeypatch, body: str) -> None:
    monkeypatch.setattr(consumer, "RENAMED", RENAMES)
    with pytest.raises(ConfigError):
        consumer.read(f"version: 1\n{body}\n".encode())


def test_a_file_with_the_present_names_has_nothing_to_change() -> None:
    assert consumer.read(b"version: 1\ngate: {max_suggestions: 5}\n")[1] == ()


def test_of_two_files_the_stricter_one_limits_the_sweep() -> None:
    """The gate reads these files too, so a limit of the organisation is never an error in it."""
    org = "sweep: {max_open: 2, quiet_hours: [{start: '18:00', end: '08:00'}]}"
    own = "sweep: {pull_requests: true, max_open: 9, max_per_week: 1, quiet_hours: []}"
    sweep = merged(org, own)[0]["sweep"]
    assert (sweep["pull_requests"], sweep["max_open"], sweep["max_per_week"]) == (True, 2, 1)
    assert [q["start"] for q in sweep["quiet_hours"]] == ["18:00"]
    assert merged(own)[0]["sweep"]["max_open"] == 9  # nobody limits it


@pytest.mark.parametrize(
    ("org", "own", "allowed"),
    [
        ("sweep: {pull_requests: true}", "", False),  # a repository speaks for itself
        ("sweep: {pull_requests: true}", "sweep: {max_open: 1}", False),
        ("sweep: {pull_requests: false}", "sweep: {pull_requests: true}", False),
        ("sweep: {max_open: 1}", "sweep: {pull_requests: true}", True),
        ("", "sweep: {pull_requests: true}", True),
    ],
)
def test_only_the_repository_allows_pull_requests(org: str, own: str, allowed: bool) -> None:
    sweep = merged(org, own)[0].get("sweep", {"pull_requests": False})
    assert sweep["pull_requests"] is allowed


@pytest.mark.parametrize(
    "rule",
    [
        "{start: 18:00, end: '08:00'}",  # YAML reads it as the number 1080
        "{start: '18:00', end: '24:00'}",
        "{start: '18:00', end: '08:00', time_zone: Berlin}",
        "{start: '18:00', end: '08:00', time_zone: ../../etc/passwd}",
        "{start: '18:00', end: '08:00', days: []}",
        "{start: '18:00', end: '08:00', days: [Friday]}",
        "{start: '18:00'}",
    ],
)
def test_quiet_hours_that_cannot_be_right_are_refused(rule: str) -> None:
    with pytest.raises(ConfigError):
        config(f"sweep: {{quiet_hours: [{rule}]}}")
