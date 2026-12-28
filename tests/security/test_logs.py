"""Logs say how a run goes and nothing of what it is about (ADR-0061, invariants 12 and 13)."""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate import logs
from emissiongate.cli import app
from emissiongate.core.ledger import Ledger

OLD_RUN = Path(__file__).resolve().parents[1] / "compat" / "0.6" / "run"
# Made up, and put together here so that no scanner takes them for real ones.
TOKENS = [
    "ghs_" + "a1B2" * 9,
    "github_pat_" + "a1B2_" * 9,
    "AKIA" + "ABCDEFGH" * 2,
    "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20,
    "-----BEGIN RSA PRIVATE " + "KEY-----\nabc\ndef\n-----END RSA PRIVATE " + "KEY-----",
]


@pytest.fixture
def out():
    stream = io.StringIO()
    yield stream
    logs.setup(io.StringIO(), "")  # not to the stream of a test that has ended


@pytest.mark.parametrize("secret", TOKENS)
@pytest.mark.parametrize("kind", ["", "json"])
def test_a_credential_is_never_printed(out, secret: str, kind: str) -> None:
    logs.setup(out, kind)
    logging.getLogger("emissiongate.x").warning("sent %s to the server", secret)
    logging.getLogger("other.library").error("failed: %s", secret)
    said = out.getvalue()
    assert said.count(logs.REMOVED) == 2 and "sent" in said
    assert secret not in said and secret[8:30] not in said


@pytest.mark.parametrize(
    ("text", "left"),
    [
        ("Authorization: Bearer abcdefghijklmnop", "Authorization: Bearer [removed]"),
        ("authorization: basic YWxhZGRpbjpvcGVu", "authorization: basic [removed]"),
        ("https://bob:hunter22@example.com/x", "https://[removed]example.com/x"),
        ("my-own-value-42 and more", "[removed] and more"),
        ("the token is missing", "the token is missing"),
    ],
)
def test_what_is_removed_and_what_stays(text: str, left: str) -> None:
    env = {"EG_PSEUDONYM_KEY": "my-own-value-42", "HOME": "and more", "API_TOKEN": "is"}
    assert logs.redacted(text, env) == left


def test_an_event_is_shown_by_a_list_of_fields(out, tmp_path: Path) -> None:
    logs.setup(out, "json")
    ledger = Ledger(tmp_path / "l.sqlite", "run-1", lambda: datetime(2026, 12, 28, tzinfo=UTC))
    ledger.append(
        state="EVALUATING",
        kind="tool_call",
        tool="github.pull",
        payload={"plan": "secret-of-the-plan"},
        detail={
            "status": "pass",
            "requests": 7,
            "found": True,
            "login": "alice",
            "repo": "owner/private-name",
            "reason": "the launch of Project X",
            "resource_id": "aws_instance.private",
            "code": "not one of ours <b>",
            "something_new": "private",
        },
    )
    ledger.close()
    (line,) = out.getvalue().splitlines()
    said = json.loads(line)
    assert said["type"] == "emissiongate.event" and said["run_id"] == "run-1"
    assert (said["detail.status"], said["detail.requests"], said["detail.found"]) == (
        "pass",
        7,
        True,
    )
    for private in ("alice", "private", "Project X", "secret-of", "ours"):
        assert private not in line


def test_without_the_setting_only_warnings_are_printed(out, tmp_path: Path) -> None:
    logs.setup(out, "")
    ledger = Ledger(tmp_path / "l.sqlite", "run-1", lambda: datetime(2026, 12, 28, tzinfo=UTC))
    ledger.append(state="X", kind="decision")
    ledger.close()
    assert out.getvalue() == ""


def test_other_libraries_stay_quiet(out) -> None:
    """httpx says each address at this level, with the repository's name."""
    logs.setup(out, "json")
    logging.getLogger("httpx").info("HTTP Request: GET https://api.github.com/repos/o/private")
    assert out.getvalue() == ""


def test_a_setting_that_is_misspelt_stops_the_program(monkeypatch) -> None:
    monkeypatch.setenv("EG_LOG", "jsno")
    done = CliRunner().invoke(app, ["config", "schema"])
    assert done.exit_code == 2 and "EG_LOG must be json" in done.output


def _otlp() -> dict:
    done = CliRunner().invoke(app, ["evidence", "export", str(OLD_RUN), "--format", "otlp"])
    assert done.exit_code == 0, done.output
    (line,) = done.output.splitlines()
    return json.loads(line)


def test_spans_are_in_the_form_the_format_asks_for() -> None:
    """opentelemetry.io/docs/specs/otlp: ids in hexadecimal, 64-bit numbers as text."""
    (resource,) = _otlp()["resourceSpans"]
    (scope,) = resource["scopeSpans"]
    root, *steps = scope["spans"]
    assert "parentSpanId" not in root and root["name"] == "emissiongate publish"
    for s in (root, *steps):
        assert len(s["traceId"]) == 32 and len(s["spanId"]) == 16
        assert int(s["traceId"], 16) and int(s["spanId"], 16) and s["kind"] == 1
        assert isinstance(s["startTimeUnixNano"], str)
        assert int(s["startTimeUnixNano"]) <= int(s["endTimeUnixNano"])
    assert all(s["parentSpanId"] == root["spanId"] for s in steps)
    assert len(root["events"]) + len(steps) == 11  # every event of the ledger
    values = {a["key"]: a["value"] for a in root["attributes"]}
    assert values["emissiongate.status"] == {"stringValue": "accepted"}
    assert values["emissiongate.metrics.events"] == {"intValue": "11"}
    assert _otlp() == _otlp()


def test_spans_have_no_names() -> None:
    text = json.dumps(_otlp())
    for private in ("alice", "bob", "example/estate", "launch in May", "aws_", "C:"):
        assert private not in text


def test_the_export_has_the_metrics_of_the_run() -> None:
    done = CliRunner().invoke(app, ["evidence", "export", str(OLD_RUN / "evaluation")])
    run = json.loads(done.output.splitlines()[0])["metrics"]
    assert run["resources_changed"] == 2 and run["resources_quantified"] == 1
    assert run["runtime_seconds"] > 0 and run["energy_label"] in ("measured", "estimated", None)
