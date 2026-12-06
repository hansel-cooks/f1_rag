"""Anthropic Messages API provider (Claude), plain httpx.

Used only with keys that users bring themselves (app/llm/byok.py).
POST https://api.anthropic.com/v1/messages with headers `x-api-key` and
`anthropic-version: 2026-10-21`. Structured output goes in
`output_config: {"format": {"type": "json_schema", "schema": ...}}`. `temperature` is not sent:
API version 2026-10-21 rejects sampling parameters on every model. Current models think by
default and thinking counts against `max_tokens`, so the output allowance is raised to at least
16000 (the documented non-streaming default); the user pays for what is used.
Stop reasons: `refusal` -> BlockedError, `max_tokens` -> InvalidResponseError (truncated).
Errors: 401/403 auth, 429 rate limit (retry-after), 529 overloaded, other 5xx unavailable.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.llm.base import (
    AuthError,
    BlockedError,
    InvalidResponseError,
    LLMRequest,
    LLMResponse,
    NotConfiguredError,
    ProviderUnavailableError,
    QuotaExhaustedError,
    TokenUsage,
)
from app.llm.groq import _seconds

BASE_URL = "https://api.anthropic.com/v1"
API_VERSION = "2026-10-21"
MIN_MAX_TOKENS = 16000


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, model: str, timeout: float = 90.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        if not api_key:
            raise NotConfiguredError("no Anthropic API key", self.name)
        self.model = model
        self._client = httpx.Client(
            base_url=BASE_URL, timeout=timeout, transport=transport,
            headers={"x-api-key": api_key, "anthropic-version": API_VERSION,
                     "content-type": "application/json"})

    def _body(self, req: LLMRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max(req.max_output_tokens, MIN_MAX_TOKENS),
            "system": req.system,
            "messages": [{"role": "user", "content": req.prompt}],
        }
        if req.json_schema is not None:
            body["output_config"] = {"format": {"type": "json_schema", "schema": req.json_schema}}
        return body

    def generate(self, request: LLMRequest) -> LLMResponse:
        start = time.perf_counter()
        try:
            resp = self._client.post("/messages", json=self._body(request))
        except httpx.TimeoutException as e:
            raise ProviderUnavailableError("Anthropic request timed out", self.name) from e
        except httpx.HTTPError as e:
            raise ProviderUnavailableError(f"Anthropic network error: {type(e).__name__}",
                                           self.name) from e
        latency = (time.perf_counter() - start) * 1000
        try:
            body = resp.json()
        except ValueError:
            body = {}
        status = resp.status_code
        err = body.get("error") if isinstance(body, dict) else None
        message = str((err or {}).get("message", "") if isinstance(err, dict) else "")[:300]

        if status == 429:
            raise QuotaExhaustedError(f"Anthropic rate limit or spend limit reached: {message}",
                                      self.name, _seconds(resp.headers.get("retry-after")))
        if status in (401, 403):
            raise AuthError(f"Anthropic rejected the API key ({status})", self.name)
        if status == 402:
            raise QuotaExhaustedError("Anthropic account billing problem", self.name)
        if status >= 500:  # includes 529 overloaded
            raise ProviderUnavailableError(f"Anthropic unavailable ({status})", self.name)
        if status >= 400:
            raise InvalidResponseError(f"Anthropic rejected the request ({status}): {message}",
                                       self.name)

        stop = body.get("stop_reason")
        if stop == "refusal":
            raise BlockedError("Claude declined the request (refusal)", self.name)
        text = "".join(str(b.get("text", "")) for b in body.get("content") or []
                       if isinstance(b, dict) and b.get("type") == "text")
        u = body.get("usage") or {}
        inp, out = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
        usage = TokenUsage(inp, out, inp + out)
        data = None
        if request.json_schema is not None:
            if stop == "max_tokens":
                raise InvalidResponseError("Anthropic output truncated (max_tokens)", self.name)
            try:
                data = json.loads(text)
            except ValueError as e:
                raise InvalidResponseError("Anthropic did not return valid JSON", self.name) from e
        return LLMResponse(text=text, data=data, provider=self.name,
                           model=str(body.get("model") or self.model), usage=usage,
                           latency_ms=latency, finish_reason=stop)
