"""What 0.6 wrote and what was written for it can still be used (ADR-0063). `tests/compat/0.6` was
made with 0.6.2 and is not made again."""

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

OLD = Path(__file__).resolve().parents[1] / "compat" / "0.6"
RUN = OLD / "run"


@pytest.mark.parametrize("command", [["evidence", "verify"], ["gate", "--replay"]])
def test_an_old_run_is_verified_and_replayed(command: list[str]) -> None:
    done = CliRunner().invoke(app, [*command, str(RUN)])
    assert done.exit_code == 0, done.output


def test_an_old_run_is_exported() -> None:
    done = CliRunner().invoke(app, ["evidence", "export", str(RUN)])
    assert done.exit_code == 0, done.output
    assert all(json.loads(line) for line in done.output.splitlines())


def test_an_old_evaluation_can_be_published() -> None:
    """After an update, a pull request evaluated before it still gets its check."""
    ev = load_evaluation(RUN / "evaluation" / "evaluation.json")[0]
    gate = load_yaml(PACKAGE_DATA / "policy.yaml")["gate"]
    found = judged(ev, gate)
    assert found.result.status == "ack_required" and found.result.reason_code is None


def test_an_old_prediction_can_be_compared() -> None:
    raw = (RUN / "evaluation" / "prediction.json").read_bytes()
    assert GatePrediction.model_validate_json(raw).machines


def test_old_configurations_are_read() -> None:
    own, org = ((OLD / f"{n}.yml").read_bytes() for n in ("config", "organisation"))
    known = {"config": consumer.parse(own), "organisation": consumer.parse(org)}
    said = {k for c in known.values() for k in c.model_dump(exclude_unset=True)}
    assert said == set(consumer.ConsumerConfig.model_fields)  # no key is left out of the files
    s = load_settings(ci=True)
    for c, o in ((known["config"], None), (None, known["organisation"])):
        consumer.merge(load_yaml(s.policy_path), load_yaml(s.suppressions_path), o, c, 0.5)
