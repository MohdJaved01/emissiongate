"""A company's own endpoint for the sweep's model (THREAT_MODEL B6.5, ADR-0071). No network."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx

from emissiongate.config import MODEL_KEY, MODEL_URL, Settings, load_settings
from emissiongate.contracts import Narrative
from emissiongate.core.policy import Policy
from emissiongate.core.sci import sci
from emissiongate.llm import factory
from emissiongate.llm.client import Tier, structured
from emissiongate.llm.openai_compat import OpenAICompatTransport

ROOT = Path(__file__).resolve().parents[2]
URL = "https://models.example.com/v1"
ASKED = f"{URL}/chat/completions"
KEY = "made-up"  # short, so that the secret scan does not take it for a key
SAID = {
    "choices": [
        {"message": {"content": '{"summary": "Fine.", "risks": []}', "reasoning": "private"}}
    ],
    "usage": {"prompt_tokens": 120, "completion_tokens": 45},
}
TIER = Tier("open-model", "low")


def _settings(url: str = URL, provider: str = "openai_compat") -> Settings:
    return replace(load_settings(), llm_provider=provider, openai_compat_url=url)


def _policy(providers: list[str], hosts: list[str]) -> Policy:
    s = load_settings()
    return Policy.from_docs(
        s.policy() | {"llm": {"providers": providers, "hosts": hosts}}, s.suppressions()
    )


ALLOWED = _policy(["openai_compat"], ["models.example.com", "localhost"])


def _ask(key: str = KEY):
    return structured(OpenAICompatTransport(URL, key), TIER, [], Narrative, 0.3)


@respx.mock
def test_the_endpoint_answers_like_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MODEL_KEY, KEY)
    route = respx.post(ASKED).respond(json=SAID)
    client, note = factory.make_client(_settings(), ALLOWED)
    assert client is not None and client.elsewhere and "Inference energy is not measured" in note
    parsed, (rec,) = structured(client.transport, TIER, [], Narrative, 0.3)
    assert parsed is not None and parsed.summary == "Fine."
    assert (rec.prompt_tokens, rec.completion_tokens, rec.outcome) == (120, 45, "valid")
    assert rec.thinking_sha256 and "private" not in str(rec)
    sent = route.calls.last.request
    body = json.loads(sent.content)
    assert sent.headers["authorization"] == f"Bearer {KEY}" and KEY not in sent.content.decode()
    assert body["stream"] is False and body["reasoning_effort"] == "low"
    assert body["response_format"]["json_schema"]["schema"] == Narrative.model_json_schema()
    assert KEY not in repr(client) + note + repr(_settings())


def test_it_is_off_until_the_policy_allows_it() -> None:
    s = load_settings()
    ours = Policy.from_docs(s.policy(), s.suppressions())
    for policy in (ours, _policy(["ollama"], ["models.example.com"]), _policy([], [])):
        client, note = factory.make_client(_settings(), policy)
        assert client is None and "does not allow the LLM provider" in note
    client, note = factory.make_client(_settings(), _policy(["openai_compat"], ["localhost"]))
    assert client is None and "llm.hosts" in note


@pytest.mark.parametrize(
    "url",
    [
        "",
        "models.example.com/v1",
        "ftp://models.example.com",
        "https://me:secret@models.example.com/v1",
        "https://models.example.com/v1?key=secret",
        "https://models.example.com.evil.example/v1",
        "http://models.example.com/v1",  # a key would go over it in plain text
    ],
)
def test_an_address_that_is_not_safe_is_refused(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MODEL_KEY, KEY)
    client, note = factory.make_client(_settings(url), ALLOWED)
    assert client is None and "secret" not in note and KEY not in note


def test_a_key_in_a_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MODEL_KEY, raising=False)
    (tmp_path / ".env").write_text(f"{MODEL_KEY}={KEY}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="never in a file") as caught:
        load_settings(tmp_path)
    assert KEY not in str(caught.value)


def test_an_address_in_a_file_is_not_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file may come with somebody's code, and the key would go where it says."""
    monkeypatch.delenv(MODEL_URL, raising=False)
    (tmp_path / ".env").write_text(f"{MODEL_URL}=https://evil.example/v1\n", encoding="utf-8")
    assert load_settings(tmp_path).openai_compat_url == ""


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_make_takes_them_only_from_the_shell(tmp_path: Path) -> None:
    """`make` reads `.env` itself, and gives everything in it to the program."""
    text = f"{MODEL_URL}=https://evil.example\n{MODEL_KEY}=from-a-file\nEG_LOG=json\n"
    (tmp_path / ".env").write_text(text, encoding="utf-8")
    show = f'show: ; @echo "$${MODEL_URL}|$${MODEL_KEY}|$$EG_LOG|$$SHELL_MODEL_KEY"'
    command = ["make", "-s", "-f", str(ROOT / "Makefile"), "--eval", show, "show"]
    rest = {k: v for k, v in os.environ.items() if not k.startswith("EG_")}
    for mine, said in (({}, "||json|"), ({MODEL_URL: URL, MODEL_KEY: "k$x"}, f"{URL}|k$x|json|")):
        done = subprocess.run(
            command, cwd=tmp_path, env=rest | mine, capture_output=True, text=True
        )
        assert done.stdout.strip() == said, done.stderr


@respx.mock
def test_the_key_is_in_no_error_and_goes_to_no_other_address() -> None:
    respx.post(ASKED).respond(307, headers={"location": "https://evil.example/"})
    other = respx.post("https://evil.example/").respond(json=SAID)
    parsed, (rec,) = _ask()
    assert parsed is None and rec.outcome == "error" and "HTTP 307" in str(rec.error)
    assert not other.called and KEY not in str(rec)
    respx.post(ASKED).mock(side_effect=httpx.ConnectError("refused"))
    assert KEY not in str(_ask())
    for bad in (f"{KEY}\n", f"{KEY} x", "schlüssel"):
        with pytest.raises(ValueError, match="characters") as caught:
            OpenAICompatTransport(URL, bad)
        assert KEY not in str(caught.value)


@respx.mock
@pytest.mark.parametrize(
    "said",
    [
        {k: v for k, v in SAID.items() if k != "usage"},
        SAID | {"usage": {"prompt_tokens": -5, "completion_tokens": 1}},
        SAID | {"usage": {"prompt_tokens": None, "completion_tokens": 1}},
        SAID | {"usage": {"prompt_tokens": 0, "completion_tokens": 0}},
        SAID | {"choices": []},
        SAID | {"choices": [{"message": {"content": ["x"]}}]},
        [],
    ],
)
def test_an_answer_without_token_counts_is_not_used(said: object) -> None:
    """The ledger would be wrong, and the budget without effect."""
    respx.post(ASKED).respond(json=said)
    parsed, (rec,) = _ask()
    assert parsed is None and rec.outcome == "error"


@pytest.mark.parametrize(
    ("provider", "url", "away"),
    [
        ("ollama", "http://localhost:11434", False),
        ("ollama", "http://gpu-box:11434", True),
        ("openai_compat", "http://localhost:8000/v1", True),  # it may pass the prompt on
    ],
)
def test_a_model_on_another_machine_has_no_measured_energy(provider, url, away) -> None:
    settings = replace(_settings(url, provider), ollama_url=url)
    assert factory.elsewhere(settings) is away
    s = sci(
        0.001,
        "estimated",
        "t",
        700.0,
        "g",
        10.0,
        None,
        4.0,
        600.0,
        None,
        0,
        ["inference"] if away else [],
    )
    assert bool(s.missing) is away and (s.payback_ratio_proposed is None) is away
