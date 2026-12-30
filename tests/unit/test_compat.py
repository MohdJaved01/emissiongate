"""What a version wrote and what was written for it can still be used (ADR-0063). The folders in
`tests/compat` were made with 0.6.2, 0.7.0, 0.8.0, 0.9.0 and 0.10.0 and are not made again."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA, load_settings, load_yaml
from emissiongate.contracts import GatePrediction
from emissiongate.core import consumer
from emissiongate.core.replay import judged
from emissiongate.orchestrator.publish import load_evaluation

COMPAT = Path(__file__).resolve().parents[1] / "compat"
VERSIONS = ["0.10", "0.6", "0.7", "0.8", "0.9"]  # as text sorts them


@pytest.fixture(params=VERSIONS)
def old(request: pytest.FixtureRequest) -> Path:
    return COMPAT / request.param


def test_every_folder_is_tested() -> None:
    assert sorted(p.name for p in COMPAT.iterdir() if p.name[0].isdigit()) == VERSIONS


@pytest.mark.parametrize("command", [["evidence", "verify"], ["gate", "--replay"]])
def test_an_old_run_is_verified_and_replayed(command: list[str], old: Path) -> None:
    done = CliRunner().invoke(app, [*command, str(old / "run")])
    assert done.exit_code == 0, done.output


@pytest.mark.parametrize("command", [["evidence", "verify"], ["gate", "--replay"]])
def test_an_old_run_in_the_us_is_replayed_with_the_factors_it_had(command: list[str]) -> None:
    """0.9.1 had no second grid value for Virginia. Its run is made again without it (ADR-0074)."""
    run = COMPAT / "0.9" / "run-us"
    assert "EPA" not in (run / "comment.md").read_text(encoding="utf-8")
    done = CliRunner().invoke(app, [*command, str(run)])
    assert done.exit_code == 0, done.output


def test_an_old_run_is_exported(old: Path) -> None:
    done = CliRunner().invoke(app, ["evidence", "export", str(old / "run")])
    assert done.exit_code == 0, done.output
    assert all(json.loads(line) for line in done.output.splitlines())


def test_an_old_evaluation_can_be_published(old: Path) -> None:
    """After an update, a pull request evaluated before it still gets its check."""
    ev = load_evaluation(old / "run" / "evaluation" / "evaluation.json")[0]
    gate = load_yaml(PACKAGE_DATA / "policy.yaml")["gate"]
    found = judged(ev, gate)
    assert found.result.status == "ack_required" and found.result.reason_code is None


def test_an_old_prediction_can_be_compared(old: Path) -> None:
    raw = (old / "run" / "evaluation" / "prediction.json").read_bytes()
    assert GatePrediction.model_validate_json(raw).machines


def test_old_configurations_are_read(old: Path) -> None:
    own, org = ((old / f"{n}.yml").read_bytes() for n in ("config", "organisation"))
    known = {"config": consumer.parse(own), "organisation": consumer.parse(org)}
    said = {k for c in known.values() for k in c.model_dump(exclude_unset=True)}
    newer = {"sweep"} if old.name in ("0.6", "0.7") else set()  # keys that they did not have
    assert said == set(consumer.ConsumerConfig.model_fields) - newer
    s = load_settings(ci=True)
    for c, o in ((known["config"], None), (None, known["organisation"])):
        consumer.merge(load_yaml(s.policy_path), load_yaml(s.suppressions_path), o, c, 0.5)
