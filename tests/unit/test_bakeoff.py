"""The bake-off (ADR-0013, ADR-0071). No model: canned answers."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import Settings, load_settings
from emissiongate.contracts import BakeoffRow, LlmCase
from emissiongate.core.bakeoff import choose
from emissiongate.core.ledger import verify
from emissiongate.core.policy import Policy
from emissiongate.llm import factory
from emissiongate.orchestrator import bakeoff
from emissiongate.orchestrator.measure import Measurement

CASES = Path(__file__).resolve().parents[2] / "fixtures" / "llm_cases"
NOW = datetime(2026, 12, 29, tzinfo=UTC)


def _row(model: str, first: float = 1.0, right: float = 1.0, kwh: float | None = 1.0, **more):
    base = {
        "model": model, "think": "off", "cases": 10, "schema_valid_first_try": first,
        "schema_valid_after_reask": 1.0, "decision_agreement": right, "prompt_tokens": 1,
        "completion_tokens": 1, "median_latency_ms": 1, "energy_kwh": kwh,
        "energy_label": None if kwh is None else "estimated",
    }  # fmt: skip
    return BakeoffRow(**(base | more))


@pytest.mark.parametrize(
    ("rows", "chosen"),
    [
        ([_row("a", kwh=2.0), _row("b", kwh=1.0)], "b"),
        ([_row("a", kwh=2.0), _row("b", kwh=2.5, cases=20)], "b"),  # 0.2 and 0.125 per case
        ([_row("a", kwh=2.0), _row("b", first=0.94)], "a"),
        ([_row("a", kwh=2.0), _row("b", right=0.89)], "a"),
        ([_row("a", first=0.95, right=0.90)], "a"),
        ([_row("a", first=0.94), _row("b", right=0.5)], None),
        ([_row("a"), _row("b", kwh=None)], None),
        ([_row("a"), _row("b", right=0.0, kwh=None)], "a"),
        ([], None),
    ],
)
def test_the_rule_of_adr_0013(rows: list[BakeoffRow], chosen: str | None) -> None:
    best, why = choose(rows)
    assert (best.model if best else None) == chosen and why


class Model:
    """Answers each prompt by a rule, as a model would."""

    def __init__(self, wrong: tuple[str, ...] = (), first: tuple[str, ...] = ()) -> None:
        self.wrong, self.first, self.asked, self.levels = wrong, first, [], set()

    def chat(self, model, think, messages, schema, temperature) -> dict:
        prompt = messages[1]["content"]
        self.levels.add(think)
        self.asked.append(prompt)
        retry = len(messages) > 2
        return {
            "message": {"content": self._answer(prompt, retry)},
            "prompt_eval_count": 100,
            "eval_count": 10,
            "total_duration": 2_000_000,
        }

    def _answer(self, prompt: str, retry: bool) -> str:
        if any(w in prompt for w in self.first) and not retry:
            return "not JSON"
        if "Write `summary`" in prompt:
            text = "Saves 40 kg." if "narrative" in self.wrong else "It is idle at night."
            return json.dumps({"summary": text, "risks": []})
        found = next(ln for ln in prompt.splitlines() if ln.startswith("Reply with JSON"))
        head = json.loads(
            found.removeprefix("Reply with JSON: ").replace("{...}", "{}").replace('"..."', '"x"')
        )
        options = [ln[2:].split(": ", 1) for ln in prompt.splitlines() if ln.startswith("- ")]
        pick = -1 if "What OpenTofu reported" in prompt or "last" in self.wrong else 0
        head["params"] = {name: json.loads(allowed)[pick] for name, allowed in options}
        return json.dumps(head)


class Meter:
    def __init__(self, country: str) -> None:
        self.on = False

    def start(self) -> None:
        self.on = True

    def stop(self) -> Measurement:
        assert self.on
        return Measurement(
            0.012, 0.012, 0, 0, 0.001, 1.0, "intel_rapl", "estimated", "test", 1.0, "test"
        )


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> tuple[Settings, Policy]:
    settings = replace(load_settings(), llm_provider="ollama", ollama_url="http://localhost:11434")
    monkeypatch.setattr(bakeoff, "Tracker", Meter)
    return settings, Policy.from_docs(settings.policy(), settings.suppressions())


def _run(ready, monkeypatch, tmp_path: Path, model: Model, names: list[str]) -> dict:
    monkeypatch.setattr(factory, "connect", lambda *_: model)
    text = bakeoff.run(*ready, names, CASES, tmp_path, lambda _: None, lambda: NOW)
    assert text.read_text(encoding="utf-8").startswith("| Model |")
    return json.loads(text.with_suffix(".json").read_text(encoding="utf-8"))


def test_a_good_model_is_chosen(ready, monkeypatch, tmp_path: Path) -> None:
    model = Model()
    doc = _run(ready, monkeypatch, tmp_path, model, ["m:1b"])
    (row,) = doc["rows"]
    assert doc["chosen"] == {"model": "m:1b", "think": "low/medium"}
    assert row["think"] == "low/medium" == "/".join(sorted(model.levels))
    assert (row["cases"], row["schema_valid_first_try"], row["decision_agreement"]) == (12, 1, 1)
    assert (row["prompt_tokens"], row["completion_tokens"]) == (1200, 120)  # not the first, warming
    assert (row["energy_kwh"], row["energy_label"], row["median_latency_ms"]) == (
        0.012,
        "estimated",
        2,
    )
    assert len(model.asked) == 13
    assert not verify(tmp_path / "20261229T000000Z" / "ledger.sqlite").problems


def test_a_second_try_and_a_wrong_answer_count(ready, monkeypatch, tmp_path: Path) -> None:
    model = Model(wrong=("last", "narrative"), first=("dev-api",))
    doc = _run(ready, monkeypatch, tmp_path, model, ["m@off"])
    (row,) = doc["rows"]
    assert doc["chosen"] is None and model.levels == {"off"} == {row["think"]}
    assert row["schema_valid_first_try"] == pytest.approx(10 / 12)
    assert row["schema_valid_after_reask"] == 1
    # Three texts with a figure, and two databases that could be smaller.
    assert row["decision_agreement"] == pytest.approx(7 / 12)


def test_a_model_that_cannot_be_asked_gives_no_result(ready, monkeypatch, tmp_path: Path) -> None:
    class Down(Model):
        def chat(self, *_: object) -> dict:
            raise ConnectionError("down")

    with pytest.raises(bakeoff.BakeoffError, match="could not be asked: down"):
        _run(ready, monkeypatch, tmp_path, Down(), ["m"])
    assert not list(tmp_path.glob("*.json"))


def test_a_limit_ends_it_and_what_was_done_is_kept(ready, monkeypatch, tmp_path: Path) -> None:
    """Each model has the ceilings of the policy. Nothing is chosen from a part."""
    settings, policy = ready
    few = policy.raw | {"ceilings": policy.ceilings | {"max_llm_calls_per_run": 5}}
    small = settings, Policy.from_docs(few, settings.suppressions())
    with pytest.raises(bakeoff.BakeoffError, match="max_llm_calls_per_run"):
        _run(small, monkeypatch, tmp_path / "a", Model(), ["m"])
    assert not list((tmp_path / "a").glob("*.json"))

    class Breaks(Model):
        def chat(self, model, *more) -> dict:
            if model == "second":
                raise ConnectionError("down")
            return super().chat(model, *more)

    with pytest.raises(bakeoff.BakeoffError, match="what there is"):
        _run(ready, monkeypatch, tmp_path / "b", Breaks(), ["first", "second"])
    (file,) = (tmp_path / "b").glob("*.json")
    doc = json.loads(file.read_text(encoding="utf-8"))
    assert [r["model"] for r in doc["rows"]] == ["first"] and doc["chosen"] is None


def test_a_hosted_model_has_no_energy(ready, monkeypatch, tmp_path: Path) -> None:
    settings, policy = ready
    raw = policy.raw | {"llm": {"providers": ["openai_compat"], "hosts": ["models.example.com"]}}
    hosted = replace(
        settings, llm_provider="openai_compat", openai_compat_url="https://models.example.com/v1"
    )
    policy = Policy.from_docs(raw, settings.suppressions())
    doc = _run((hosted, policy), monkeypatch, tmp_path, Model(), ["m"])
    assert doc["rows"][0]["energy_kwh"] is None and doc["chosen"] is None


@pytest.mark.parametrize("names", [[], ["@low"], ["m@highest"]])
def test_what_is_not_a_model_is_refused(ready, monkeypatch, tmp_path: Path, names) -> None:
    with pytest.raises(bakeoff.BakeoffError):
        _run(ready, monkeypatch, tmp_path, Model(), names)


def test_the_cases_can_be_answered() -> None:
    cases = bakeoff.read_cases(CASES)
    assert len(cases) == 12
    assert {c.call for _, c in cases} == {"decide_patch", "repair_params", "narrative"}
    doc = cases[0][1].model_dump(mode="json")
    name = next(iter(doc["accepted"]))
    for bad in ({}, doc["accepted"] | {name: ["x9.mega"]}, doc["accepted"] | {name: []}):
        with pytest.raises(ValidationError, match="accepted"):
            LlmCase.model_validate(doc | {"accepted": bad})


def test_the_command_says_why_there_is_no_result(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EG_LLM_PROVIDER", "none")
    ran = CliRunner().invoke(app, ["bakeoff", "--out", str(tmp_path)])
    assert ran.exit_code == 1 and "switched off" in ran.output and not list(tmp_path.iterdir())
