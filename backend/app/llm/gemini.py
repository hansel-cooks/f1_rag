"""Google Gemini API (generateContent) provider.

Reference checked 2026-12-05 (ai.google.dev → aistudio.google.com docs):
POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
The key goes in the `x-goog-api-key` header, never the `?key=` query parameter, so it
cannot leak through logged URLs.

Free tier: Google may use prompts and responses to improve its products. Paid use starts
only if someone sets up billing for the project in AI Studio; this code never does.
"""

from __future__ import annotations

import json
import re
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

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
# Text models the pricing page listed as "Free of charge" on the free tier (2026-12-05).
FREE_TIER_MODELS = frozenset({
    "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite",
})
_BLOCK_FINISH = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII",
                 "LANGUAGE"}


def _parse_duration(s: str | None) -> float | None:
    m = re.fullmatch(r"\s*([\d.]+)s\s*", s or "")
    return float(m.group(1)) if m else None


def _quota_details(body: dict[str, Any]) -> tuple[float | None, str]:
    """Pull retryDelay and the quota window from google.rpc error details, if present."""
    retry, scope = None, "unknown"
    for d in body.get("error", {}).get("details", []) or []:
        t = str(d.get("@type", ""))
        if t.endswith("RetryInfo"):
            retry = _parse_duration(d.get("retryDelay"))
        if t.endswith("QuotaFailure"):
            ids = " ".join(str(v.get("quotaId", "")) for v in d.get("violations", []))
            if "PerDay" in ids:
                scope = "day"
            elif "PerMinute" in ids:
                scope = "minute"
    return retry, scope


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, timeout: float = 60.0,
                 transport: httpx.BaseTransport | None = None,
                 thinking_level: str = "") -> None:
        if not api_key:
            raise NotConfiguredError("GEMINI_API_KEY is not set", self.name)
        self.model = model
        # Gemini 3.x models think by default, and thought tokens count against
        # maxOutputTokens. "" leaves the model default; e.g. "low" cuts latency and token use.
        self.thinking_level = thinking_level
        self._client = httpx.Client(
            base_url=BASE_URL, timeout=timeout, transport=transport,
            headers={"x-goog-api-key": api_key, "content-type": "application/json"})

    def _body(self, req: LLMRequest) -> dict[str, Any]:
        cfg: dict[str, Any] = {"maxOutputTokens": req.max_output_tokens,
                               "temperature": req.temperature}
        if req.json_schema is not None:
            cfg["responseMimeType"] = "application/json"
            cfg["responseJsonSchema"] = req.json_schema
        if self.thinking_level:
            cfg["thinkingConfig"] = {"thinkingLevel": self.thinking_level}
        return {
            "systemInstruction": {"parts": [{"text": req.system}]},
            "contents": [{"role": "user", "parts": [{"text": req.prompt}]}],
            "generationConfig": cfg,
        }

    def generate(self, request: LLMRequest) -> LLMResponse:
        start = time.perf_counter()
        try:
            resp = self._client.post(f"/models/{self.model}:generateContent",
                                     json=self._body(request))
        except httpx.TimeoutException as e:
            raise ProviderUnavailableError("Gemini request timed out", self.name) from e
        except httpx.HTTPError as e:
            raise ProviderUnavailableError(f"Gemini network error: {type(e).__name__}",
                                           self.name) from e
        latency = (time.perf_counter() - start) * 1000
        try:
            body = resp.json()
        except ValueError:
            body = {}

        status = resp.status_code
        err = body.get("error") if isinstance(body, dict) else None
        message = str(err.get("message", "") if isinstance(err, dict) else err or "")[:300]
        if status == 429:
            retry, scope = _quota_details(body)
            raise QuotaExhaustedError(f"Gemini quota exhausted: {message}", self.name,
                                      retry, scope)
        details = (err.get("details") or []) if isinstance(err, dict) else []
        reasons = {str(d.get("reason", "")) for d in details if isinstance(d, dict)}
        # Google answers an invalid key with 400 INVALID_ARGUMENT / API_KEY_INVALID.
        if status in (401, 403) or reasons & {"API_KEY_INVALID", "API_KEY_EXPIRED",
                                              "API_KEY_SERVICE_BLOCKED"}:
            raise AuthError(f"Gemini rejected the API key ({status})", self.name)
        if status >= 500:
            raise ProviderUnavailableError(f"Gemini server error {status}", self.name)
        if status >= 400:
            raise InvalidResponseError(f"Gemini rejected the request ({status}): {message}",
                                       self.name)

        block = body.get("promptFeedback", {}).get("blockReason")
        if block:
            raise BlockedError(f"Gemini blocked the prompt: {block}", self.name)
        cands = body.get("candidates") or []
        if not cands:
            raise InvalidResponseError("Gemini returned no candidates", self.name)
        finish = cands[0].get("finishReason")
        if finish in _BLOCK_FINISH:
            raise BlockedError(f"Gemini stopped with finishReason={finish}", self.name)
        parts = cands[0].get("content", {}).get("parts", []) or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))

        um = body.get("usageMetadata", {}) or {}
        out = int(um.get("candidatesTokenCount", 0)) + int(um.get("thoughtsTokenCount", 0))
        usage = TokenUsage(int(um.get("promptTokenCount", 0)), out,
                           int(um.get("totalTokenCount", 0)))

        data = None
        if request.json_schema is not None:
            if finish == "MAX_TOKENS":
                raise InvalidResponseError("Gemini output truncated (MAX_TOKENS)", self.name)
            try:
                data = json.loads(text)
            except ValueError as e:
                raise InvalidResponseError("Gemini did not return valid JSON", self.name) from e
        return LLMResponse(text=text, data=data, provider=self.name,
                           model=str(body.get("modelVersion") or self.model), usage=usage,
                           latency_ms=latency, finish_reason=finish)
