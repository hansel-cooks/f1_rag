"""OpenAI chat-completions providers: OpenAI itself and OpenRouter (same wire format).

Used only with keys that users bring themselves (app/llm/byok.py). The base URL is fixed per
class; nothing in a request can change where the key is sent.

OpenAI: POST https://api.openai.com/v1/chat/completions, `Authorization: Bearer <key>`,
`response_format: {"type": "json_schema", "json_schema": {"name", "strict", "schema"}}`.
`temperature` is not sent: reasoning models accept only the default.

OpenRouter: POST https://openrouter.ai/api/v1/chat/completions with the same body (but
`max_tokens`, the name every OpenRouter model accepts), plus `provider.require_parameters =
true` so the request is routed only to upstream providers that honour it. Many models support
only JSON mode (`response_format: {"type": "json_object"}`), not a JSON schema; OpenRouter then
answers 404 "No endpoints found that can handle the requested parameters". The request is
retried once in JSON mode with the schema written into the system prompt. Either way the
answer is validated on our side (ask/service.validate_answer), so a looser format cannot let
an unchecked claim through.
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
from app.llm.groq import _seconds, strict_compatible


def parse_json(text: str) -> Any:
    """JSON from model output; tolerates a ```json fence or text around one object."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the output")
    return json.loads(t[start:end + 1])


class OpenAICompatProvider:
    name = "openai-compatible"
    label = "OpenAI-compatible"
    base_url = ""

    def __init__(self, api_key: str, model: str, timeout: float = 60.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        if not api_key:
            raise NotConfiguredError(f"no {self.label} API key", self.name)
        self.model = model
        self._client = httpx.Client(
            base_url=self.base_url, timeout=timeout, transport=transport,
            headers={"authorization": f"Bearer {api_key}", "content-type": "application/json",
                     **self.extra_headers()})

    def extra_headers(self) -> dict[str, str]:
        return {}

    def _body(self, req: LLMRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "max_completion_tokens": req.max_output_tokens,
            "messages": [{"role": "system", "content": req.system},
                         {"role": "user", "content": req.prompt}],
        }
        if req.json_schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": req.schema_name, "strict": strict_compatible(req.json_schema),
                "schema": req.json_schema}}
        return body

    def generate(self, request: LLMRequest) -> LLMResponse:
        start = time.perf_counter()
        try:
            resp = self._client.post("/chat/completions", json=self._body(request))
        except httpx.TimeoutException as e:
            raise ProviderUnavailableError(f"{self.label} request timed out", self.name) from e
        except httpx.HTTPError as e:
            raise ProviderUnavailableError(f"{self.label} network error: {type(e).__name__}",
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
            raise QuotaExhaustedError(f"{self.label} rate limit or quota reached: {message}",
                                      self.name, _seconds(resp.headers.get("retry-after")))
        if status == 402:
            raise QuotaExhaustedError(f"{self.label} account has insufficient credit", self.name)
        if status in (401, 403):
            raise AuthError(f"{self.label} rejected the API key ({status})", self.name)
        if status >= 500:
            raise ProviderUnavailableError(f"{self.label} unavailable ({status})", self.name)
        if status >= 400:
            raise InvalidResponseError(f"{self.label} rejected the request ({status}): {message}",
                                       self.name)

        choice = (body.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        if msg.get("refusal"):
            raise BlockedError(f"{self.label} model refused the request", self.name)
        text = str(msg.get("content") or "")
        finish = choice.get("finish_reason")
        if finish == "content_filter":
            raise BlockedError(f"{self.label} stopped on its content filter", self.name)
        u = body.get("usage") or {}
        usage = TokenUsage(int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0)),
                           int(u.get("total_tokens", 0)))
        data = None
        if request.json_schema is not None:
            if finish == "length":
                raise InvalidResponseError(f"{self.label} output truncated (length)", self.name)
            try:
                data = parse_json(text)
            except ValueError as e:
                raise InvalidResponseError(f"{self.label} did not return valid JSON",
                                           self.name) from e
        return LLMResponse(text=text, data=data, provider=self.name,
                           model=str(body.get("model") or self.model), usage=usage,
                           latency_ms=latency, finish_reason=finish)


class OpenAIProvider(OpenAICompatProvider):
    name = "openai"
    label = "OpenAI"
    base_url = "https://api.openai.com/v1"


class OpenRouterProvider(OpenAICompatProvider):
    name = "openrouter"
    label = "OpenRouter"
    base_url = "https://openrouter.ai/api/v1"

    def extra_headers(self) -> dict[str, str]:
        return {"x-title": "RaceControl AI"}  # app attribution only; no user data

    json_mode = False  # set after a 404 for the schema form: use JSON mode instead

    def _body(self, req: LLMRequest) -> dict[str, Any]:
        body = super()._body(req)
        body["max_tokens"] = body.pop("max_completion_tokens")
        if req.json_schema is not None:
            body["provider"] = {"require_parameters": True}
            if self.json_mode:
                body["response_format"] = {"type": "json_object"}
                body["messages"][0]["content"] = (
                    f"{req.system}\nReply with one JSON object, and nothing else, that matches "
                    f"this JSON Schema:\n{json.dumps(req.json_schema)}")
        return body

    def generate(self, request: LLMRequest) -> LLMResponse:
        try:
            return super().generate(request)
        except InvalidResponseError as e:
            unsupported = "(404)" in str(e) and "No endpoints found" in str(e)
            if not unsupported or self.json_mode or request.json_schema is None:
                raise
            self.json_mode = True
        try:
            return super().generate(request)
        except InvalidResponseError as e:
            if "(404)" in str(e) and "No endpoints found" in str(e):
                raise InvalidResponseError(
                    "No provider of this model on OpenRouter accepts the answer format "
                    "(structured JSON); choose another model", self.name) from e
            raise
