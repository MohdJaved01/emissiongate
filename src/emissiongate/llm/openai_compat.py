"""A company's own endpoint with the OpenAI-compatible Chat Completions API (ADR-0071). Off unless
the policy allows the provider and the host. httpx, no SDK, not streaming.

The key is only in the header. It is in no setting, error, report or ledger.
"""

from __future__ import annotations

import os
import re
import ssl
import time

import httpx

KEY = re.compile(r"[!-~]{1,4096}")  # anything else would appear in httpx's error


class OpenAICompatTransport:
    def __init__(
        self, url: str, key: str = "", timeout_s: float = 120.0, client: httpx.Client | None = None
    ) -> None:
        if key and not KEY.fullmatch(key):
            raise ValueError("the key has characters that no key has")
        self.url = url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._client = client or _client(timeout_s)

    def chat(
        self,
        model: str,
        think: str,
        messages: list[dict[str, str]],
        schema: dict,
        temperature: float,
    ) -> dict:
        """One round trip, in the shape of Ollama's answer (`LLMTransport`)."""
        body = {
            "model": model,
            "messages": messages,
            "stream": False,
            "temperature": temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.get("title", "answer"), "schema": schema},
            },
        }
        if think != "off":
            body["reasoning_effort"] = think
        started = time.monotonic()
        resp = self._client.post(f"{self.url}/chat/completions", json=body, headers=self._headers)
        if resp.status_code != 200:  # also a redirect: the key goes to no other address
            raise httpx.HTTPError(f"the endpoint answered with HTTP {resp.status_code}")
        doc = resp.json()
        try:
            message, usage = doc["choices"][0]["message"], doc["usage"]
            asked, answered = int(usage["prompt_tokens"]), int(usage["completion_tokens"])
            content = message.get("content") or ""
            thinking = message.get("reasoning_content") or message.get("reasoning")
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
            # Without the tokens the ledger would be wrong and the budget without effect.
            raise ValueError("the endpoint's answer has no message or no token counts") from exc
        if min(asked, answered) <= 0 or not isinstance(content, str):
            raise ValueError("the endpoint's answer has no message or no token counts")
        return {
            "message": {
                "content": content,
                "thinking": thinking if isinstance(thinking, str) else None,
            },
            "prompt_eval_count": asked,
            "eval_count": answered,
            "total_duration": int((time.monotonic() - started) * 1e9),
        }


def _client(timeout_s: float) -> httpx.Client:
    """No proxy from the environment, but a company's own certificates, as in the gate."""
    ca = os.environ.get("SSL_CERT_FILE")
    verify: ssl.SSLContext | bool = ssl.create_default_context(cafile=ca) if ca else True
    return httpx.Client(timeout=timeout_s, trust_env=False, follow_redirects=False, verify=verify)
