"""Build the LLM client from config; model names and think levels come only from EG_* settings."""

from __future__ import annotations

import os
from dataclasses import dataclass

import httpx

from emissiongate.config import MODEL_KEY, Settings
from emissiongate.core.policy import Policy
from emissiongate.core.policyfile import PolicyFile
from emissiongate.llm.client import LLMTransport, Tier
from emissiongate.llm.ollama import OllamaTransport
from emissiongate.llm.openai_compat import OpenAICompatTransport

HERE = ("localhost", "127.0.0.1", "::1")
OLLAMA, HOSTED = "ollama", "openai_compat"


@dataclass(frozen=True)
class LLM:
    transport: LLMTransport
    small: Tier  # planning, classification, narrative (EG_THINK_SMALL)
    large: Tier  # patch decision, parameter repair (EG_THINK_LARGE)
    provider: str = OLLAMA
    elsewhere: bool = False  # not on this machine, so its energy is not measured


def _address(settings: Settings) -> tuple[str, str]:
    if settings.llm_provider == HOSTED:
        return "EG_OPENAI_COMPAT_URL", settings.openai_compat_url
    return "EG_OLLAMA_URL", settings.ollama_url


def refusal(settings: Settings, policy: Policy) -> str | None:
    """Why no model may be asked, or None. The switch is `EG_LLM_PROVIDER=none`; the policy names
    the providers and the machines that prompts may go to (ADR-0051)."""
    allowed = PolicyFile.model_validate(policy.raw).llm
    if settings.llm_provider == "none":
        return "The model is switched off (EG_LLM_PROVIDER=none)"
    if settings.llm_provider not in allowed.providers:
        return f"The policy does not allow the LLM provider {settings.llm_provider!r}"
    name, address = _address(settings)
    try:
        url = httpx.URL(address)
    except httpx.InvalidURL:
        return f"{name} is not an address"
    if url.scheme not in ("http", "https") or url.userinfo or url.query:
        return f"{name} must be http or https, without a user or a query"
    if url.host not in allowed.hosts:
        return f"The policy does not allow prompts to go to {url.host!r} (llm.hosts)"
    has_key = settings.llm_provider == HOSTED and bool(os.environ.get(MODEL_KEY))
    if has_key and url.scheme != "https" and url.host not in HERE:
        return f"{name} must be https: a key is sent to it"
    return None


class Unusable(RuntimeError):
    """The model's server cannot be asked."""


def connect(settings: Settings, models: set[str]) -> LLMTransport:
    """The server that the settings name. Ask `refusal` first."""
    if settings.llm_provider == HOSTED:
        try:
            return OpenAICompatTransport(settings.openai_compat_url, os.environ.get(MODEL_KEY, ""))
        except (OSError, ValueError) as exc:  # the key, or the file with certificates
            raise Unusable(f"The endpoint cannot be asked: {exc}") from exc
    ollama = OllamaTransport(settings.ollama_url, settings.num_ctx)
    try:
        missing = sorted(models - set(ollama.available_models()))
    except httpx.HTTPError as exc:
        why = f"Ollama not reachable at {settings.ollama_url} ({type(exc).__name__})"
        raise Unusable(why) from exc
    if missing:
        raise Unusable(f"Ollama has no {', '.join(missing)} (run `make models`)")
    return ollama


def elsewhere(settings: Settings) -> bool:
    """An endpoint may pass the prompt on, so it counts as elsewhere whatever its address."""
    host = httpx.URL(_address(settings)[1]).host
    return settings.llm_provider == HOSTED or host not in HERE


def make_client(settings: Settings, policy: Policy) -> tuple[LLM | None, str]:
    """Return (client, note). Without a model the run continues in offline behaviour."""
    if why := refusal(settings, policy):
        return None, f"{why}; offline behaviour (rule-based choices, templated prose)."
    if not settings.model_small or not settings.model_large:
        return None, "EG_MODEL_SMALL/EG_MODEL_LARGE not set; offline behaviour."
    try:
        client = connect(settings, {settings.model_small, settings.model_large})
    except Unusable as exc:
        return None, (
            f"{exc}; the run continued in offline behaviour (rule-based choices, templated prose)."
        )
    small = Tier(settings.model_small, settings.think_small)
    large = Tier(settings.model_large, settings.think_large)
    away = elsewhere(settings)
    host = httpx.URL(_address(settings)[1]).host
    where = f"on {host}, another machine" if away else "on this machine, via Ollama"
    note = (
        f"LLM: {small.label} (narrative), {large.label} (decisions, repair), {where}. "
        "The model chooses among allowed options and writes prose; every number comes from the "
        "deterministic core."
    )
    if away:
        note += " Inference energy is not measured."
    return LLM(client, small, large, settings.llm_provider, away), note
