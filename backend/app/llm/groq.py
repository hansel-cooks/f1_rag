"""Groq chat-completions provider (OpenAI-compatible API).

Reference checked 2026-12-05 (console.groq.com/docs):
POST https://api.groq.com/openai/v1/chat/completions, `Authorization: Bearer <key>`.
`service_tier` is never sent: flex/performance tiers belong to the paid Developer plan.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.llm.base import (
    AuthError,
    InvalidResponseError,
    LLMRequest,
    LLMResponse,
    NotConfiguredError,
    ProviderUnavailableError,
    QuotaExhaustedError,
    TokenUsage,
)

BASE_URL = "https://api.groq.com/openai/v1"
# Models documented as supporting response_format json_schema (2026-12-05).
JSON_SCHEMA_MODELS = frozenset({
    "openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b",
    "meta-models/muse-spark-open", "openai/gpt-oss-safeguard-20b",
})
STRICT_MODELS = JSON_SCHEMA_MODELS - {"openai/gpt-oss-safeguard-20b"}


def strict_compatible(schema: dict[str, Any]) -> bool:
    """Groq strict mode needs every property required and additionalProperties false."""
    if schema.get("type") == "object" or "properties" in schema:
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is not False:
            return False
        if set(schema.get("required", [])) != set(props):
            return False
        return all(strict_compatible(v) for v in props.values())
    if "items" in schema and isinstance(schema["items"], dict):
        return strict_compatible(schema["items"])
    return True


def _seconds(value: str | None) -> float | None:
    """'7.66s', '2m59.56s', '1h2m3s' or a bare number of seconds."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    total, num = 0.0, ""
    units = {"h": 3600, "m": 60, "s": 1}
    i = 0
    while i < len(value):
        ch = value[i]
        if ch.isdigit() or ch == ".":
            num += ch
        elif value.startswith("ms", i):
            total += float(num or 0) / 1000
            num, i = "", i + 1
        elif ch in units:
            total += float(num or 0) * units[ch]
            num = ""
        else:
            return None
        i += 1
    return total


class GroqProvider:
    name = "groq"

    def __init__(self, api_key: str, model: str, timeout: float = 60.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        if not api_key:
            raise NotConfiguredError("GROQ_API_KEY is not set", self.name)
        self.model = model
        self._client = httpx.Client(
            base_url=BASE_URL, timeout=timeout, transport=transport,
            headers={"authorization": f"Bearer {api_key}", "content-type": "application/json"})

    def _body(self, req: LLMRequest) -> dict[str, Any]:
        system = req.system
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": req.temperature,
            "max_completion_tokens": req.max_output_tokens,
        }
        if req.json_schema is not None:
            if self.model in JSON_SCHEMA_MODELS:
                strict = self.model in STRICT_MODELS and strict_compatible(req.json_schema)
                body["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": req.schema_name, "strict": strict, "schema": req.json_schema}}
            else:
                # JSON mode only guarantees syntax; the prompt must ask for the shape.
                body["response_format"] = {"type": "json_object"}
                system += ("\n\nRespond with a single JSON object matching this JSON Schema:\n"
                           + json.dumps(req.json_schema))
        body["messages"] = [{"role": "system", "content": system},
                            {"role": "user", "content": req.prompt}]
        return body

    def generate(self, request: LLMRequest) -> LLMResponse:
        start = time.perf_counter()
        try:
            resp = self._client.post("/chat/completions", json=self._body(request))
        except httpx.TimeoutException as e:
            raise ProviderUnavailableError("Groq request timed out", self.name) from e
        except httpx.HTTPError as e:
            raise ProviderUnavailableError(f"Groq network error: {type(e).__name__}",
                                           self.name) from e
        latency = (time.perf_counter() - start) * 1000
        try:
            body = resp.json()
        except ValueError:
            body = {}
        status = resp.status_code
        message = str((body.get("error") or {}).get("message", ""))[:300]

        if status == 429:
            retry = _seconds(resp.headers.get("retry-after"))
            # Per Groq docs, the *-requests headers describe the per-day request limit.
            scope = "day" if resp.headers.get("x-ratelimit-remaining-requests") == "0" \
                else "minute"
            if scope == "day":
                retry = _seconds(resp.headers.get("x-ratelimit-reset-requests")) or retry
            raise QuotaExhaustedError(f"Groq rate limit reached: {message}", self.name,
                                      retry, scope)
        if status in (401, 403):
            raise AuthError(f"Groq rejected the API key ({status})", self.name)
        if status in (498, 500, 502, 503) or status >= 500:
            raise ProviderUnavailableError(f"Groq unavailable ({status})", self.name)
        if status >= 400:
            raise InvalidResponseError(f"Groq rejected the request ({status}): {message}",
                                       self.name)

        choice = (body.get("choices") or [{}])[0]
        text = str((choice.get("message") or {}).get("content") or "")
        finish = choice.get("finish_reason")
        u = body.get("usage") or {}
        usage = TokenUsage(int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0)),
                           int(u.get("total_tokens", 0)))
        data = None
        if request.json_schema is not None:
            if finish == "length":
                raise InvalidResponseError("Groq output truncated (length)", self.name)
            try:
                data = json.loads(text)
            except ValueError as e:
                raise InvalidResponseError("Groq did not return valid JSON", self.name) from e
        return LLMResponse(text=text, data=data, provider=self.name,
                           model=str(body.get("model") or self.model), usage=usage,
                           latency_ms=latency, finish_reason=finish)
