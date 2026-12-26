"""Build the LLM client from config; model names and think levels come only from EG_* settings."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from emissiongate.config import Settings
from emissiongate.core.policy import Policy
from emissiongate.core.policyfile import PolicyFile
from emissiongate.llm.client import LLMTransport, Tier
from emissiongate.llm.ollama import OllamaTransport


@dataclass(frozen=True)
class LLM:
    transport: LLMTransport
    small: Tier  # planning, classification, narrative (EG_THINK_SMALL)
    large: Tier  # patch decision, parameter repair (EG_THINK_LARGE)


def refusal(settings: Settings, policy: Policy) -> str | None:
    """Why no model may be asked, or None. The switch is `EG_LLM_PROVIDER=none`; the policy names
    the providers and the machines that prompts may go to (ADR-0051)."""
    allowed = PolicyFile.model_validate(policy.raw).llm
    if settings.llm_provider == "none":
        return "The model is switched off (EG_LLM_PROVIDER=none)"
    if settings.llm_provider not in allowed.providers:
        return f"The policy does not allow the LLM provider {settings.llm_provider!r}"
    try:
        url = httpx.URL(settings.ollama_url)
    except httpx.InvalidURL:
        return "EG_OLLAMA_URL is not an address"
    if url.scheme not in ("http", "https") or url.userinfo:
        return "EG_OLLAMA_URL must be http or https, without a user"
    if url.host not in allowed.hosts:
        return f"The policy does not allow prompts to go to {url.host!r} (llm.hosts)"
    return None


def make_client(settings: Settings, policy: Policy) -> tuple[LLM | None, str]:
    """Return (client, note). Without a model the run continues in offline behaviour."""
    if why := refusal(settings, policy):
        return None, f"{why}; offline behaviour (rule-based choices, templated prose)."
    if not settings.model_small or not settings.model_large:
        return None, "EG_MODEL_SMALL/EG_MODEL_LARGE not set; offline behaviour."
    transport = OllamaTransport(settings.ollama_url, settings.num_ctx)
    try:
        models = transport.available_models()
    except httpx.HTTPError as exc:
        return None, (
            f"Ollama not reachable at {settings.ollama_url} ({type(exc).__name__}); the run "
            "continued in offline behaviour (rule-based choices, templated prose)."
        )
    missing = sorted({settings.model_small, settings.model_large} - set(models))
    if missing:
        return None, f"Ollama has no {', '.join(missing)} (run `make models`); offline behaviour."
    small = Tier(settings.model_small, settings.think_small)
    large = Tier(settings.model_large, settings.think_large)
    return LLM(transport, small, large), (
        f"Local LLM: {small.label} (narrative), {large.label} (decisions, repair) via Ollama. "
        "The model chooses among allowed options and writes prose; every number comes from the "
        "deterministic core."
    )
