"""Bring-your-own-key LLM access.

A user's key arrives with each request, is used for that request only, and is then dropped:
  - a fresh provider client (and HTTP connection pool) is built per request and closed after,
    so no key is ever held in shared or global state and users cannot see each other's keys;
  - the key is never written to the database, logs or traces; provider error text is scrubbed
    of it before it is logged or stored, and `llm_calls` rows are tagged `user:<provider>`
    without the key, so the owner's local caps and cooldowns never mix with user calls;
  - each provider has one fixed HTTPS endpoint in code (PROVIDERS); nothing in a request can
    change where a key is sent (no base URL parameter);
  - there is no fallback to the server's own keys: if a user's provider fails, the answer falls
    back to the retrieved sources only. Users may only use providers they configured.

Model lists come from each provider's own models endpoint, which costs no tokens; calling it
is also how a key is checked when the user connects.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import log
from app.db.models import LLMCall
from app.llm.anthropic import API_VERSION as ANTHROPIC_VERSION
from app.llm.anthropic import AnthropicProvider
from app.llm.base import (
    AuthError,
    BlockedError,
    InvalidResponseError,
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    NotConfiguredError,
    ProviderUnavailableError,
    QuotaExhaustedError,
)
from app.llm.gemini import GeminiProvider
from app.llm.groq import GroqProvider
from app.llm.openai_compat import OpenAIProvider, OpenRouterProvider

logger = logging.getLogger(__name__)

MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,119}$")
GEMINI_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,79}$")  # goes into the URL path
MAX_MODELS = 300
# Strings that look like provider keys, removed from any provider error text we keep.
_KEYISH = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|gsk_[A-Za-z0-9]{8,}|AIza[A-Za-z0-9_-]{20,}"
                     r"|sk-ant-[A-Za-z0-9_-]{8,}|sk-or-[A-Za-z0-9_-]{8,})")


@dataclass(frozen=True)
class ProviderInfo:
    id: str
    label: str
    host: str  # the only host this provider's key is ever sent to
    default_model: str | None
    data_note: str


PROVIDERS: dict[str, ProviderInfo] = {p.id: p for p in (
    ProviderInfo("gemini", "Google Gemini", "generativelanguage.googleapis.com",
                 "gemini-3.8-flash",
                 "On Gemini's free tier, Google may use prompts and answers to improve its "
                 "products."),
    ProviderInfo("groq", "Groq", "api.groq.com", "openai/gpt-oss-20b",
                 "Groq's terms apply to your requests."),
    ProviderInfo("openai", "OpenAI (GPT)", "api.openai.com", None,
                 "OpenAI's API terms apply to your requests."),
    ProviderInfo("anthropic", "Anthropic (Claude)", "api.anthropic.com", "claude-opus-5-5",
                 "Anthropic's API terms apply to your requests."),
    ProviderInfo("openrouter", "OpenRouter", "openrouter.ai", None,
                 "OpenRouter forwards requests to the model's provider; both sets of terms "
                 "apply. Models marked free may log prompts."),
)}


class ByokError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def scrub(text: str, secret: str = "") -> str:
    if secret:
        text = text.replace(secret, "***")
    return _KEYISH.sub("***", text)


def check_model(provider: str, model: str) -> str:
    model = model.strip()
    pattern = GEMINI_MODEL_RE if provider == "gemini" else MODEL_RE
    if not pattern.fullmatch(model) or ".." in model or "//" in model:
        raise ByokError(422, "llm_model_invalid", "The model name contains invalid characters.")
    return model


def build_user_provider(provider: str, model: str, api_key: str, timeout: float,
                        transport: httpx.BaseTransport | None = None) -> LLMProvider:
    if provider not in PROVIDERS:
        raise ByokError(422, "llm_provider_unknown", f"Unknown provider {provider[:30]!r}.")
    model = check_model(provider, model)
    if provider == "gemini":
        return GeminiProvider(api_key, model, timeout, transport, thinking_level="low")
    if provider == "groq":
        return GroqProvider(api_key, model, timeout, transport)
    if provider == "openai":
        return OpenAIProvider(api_key, model, timeout, transport)
    if provider == "anthropic":
        return AnthropicProvider(api_key, model, max(timeout, 90.0), transport)
    return OpenRouterProvider(api_key, model, timeout, transport)


_STATUS = {QuotaExhaustedError: "quota_exhausted", ProviderUnavailableError: "unavailable",
           AuthError: "auth_error", BlockedError: "blocked", InvalidResponseError: "invalid",
           NotConfiguredError: "not_configured"}


class UserGenerator:
    """Generate callable for one request with one user's credentials."""

    def __init__(self, provider: LLMProvider, api_key: str,
                 sessions: sessionmaker[Session] | None) -> None:
        self.provider = provider
        self._secret = api_key
        self.sessions = sessions

    def __call__(self, request: LLMRequest) -> LLMResponse:
        name = self.provider.name
        try:
            resp = self.provider.generate(request)
        except LLMError as e:
            e.args = (scrub(str(e), self._secret),)
            self._record(request, _STATUS.get(type(e), "error"), error=str(e))
            log(logger, logging.WARNING, "user llm call failed", provider=name,
                error_type=type(e).__name__, error=str(e)[:200])
            raise
        self._record(request, "ok", resp)
        log(logger, logging.INFO, "user llm call ok", provider=name, model=resp.model,
            input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
            ms=round(resp.latency_ms))
        return LLMResponse(**{**resp.__dict__, "attempts": [name]})

    def _record(self, req: LLMRequest, status: str, resp: LLMResponse | None = None,
                error: str | None = None) -> None:
        if self.sessions is None:
            return
        try:
            with self.sessions() as db:
                u = resp.usage if resp else None
                db.add(LLMCall(
                    created_at=datetime.now(UTC), provider=f"user:{self.provider.name}",
                    model=(resp.model if resp else self.provider.model)[:100],
                    purpose=req.purpose, trace_id=req.trace_id,
                    prompt_sha256=hashlib.sha256((req.system + "\n" + req.prompt).encode())
                    .hexdigest(), status=status, sent=True,
                    input_tokens=u.input_tokens if u else 0,
                    output_tokens=u.output_tokens if u else 0,
                    total_tokens=(u.total_tokens or u.input_tokens + u.output_tokens) if u else 0,
                    estimated_tokens=0, latency_ms=resp.latency_ms if resp else None,
                    error=error[:500] if error else None))
                db.commit()
        except Exception as e:  # noqa: BLE001 - usage records must not break an answer
            log(logger, logging.ERROR, "user llm call not recorded", error=type(e).__name__)

    def close(self) -> None:
        client = getattr(self.provider, "_client", None)
        if isinstance(client, httpx.Client):
            client.close()

# -- model lists (also the key check) -------------------------------------------------------


_SKIP = ("embed", "tts", "whisper", "audio", "realtime", "transcribe", "image", "moderation",
         "guard", "search", "dall-e", "davinci", "babbage", "speech", "live", "veo", "imagen")


def _skip(model_id: str) -> bool:
    m = model_id.lower()
    return any(s in m for s in _SKIP)


# Error reasons that mean "this key is not usable", whatever the HTTP status. Google answers an
# invalid key with 400 INVALID_ARGUMENT / API_KEY_INVALID, not 401.
KEY_ERROR_REASONS = {"API_KEY_INVALID", "API_KEY_EXPIRED", "API_KEY_SERVICE_BLOCKED",
                     "invalid_api_key", "authentication_error"}


def provider_error(resp: httpx.Response) -> tuple[str, str]:
    """(reason, message) from a provider's JSON error body, best effort; both may be empty."""
    try:
        body = resp.json()
    except ValueError:
        return "", ""
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, str):
        return "", err
    if not isinstance(err, dict):
        return "", ""
    reasons = [str(d.get("reason", "")) for d in err.get("details") or [] if isinstance(d, dict)]
    reason = next((r for r in reasons if r), "") or str(err.get("code") if isinstance(
        err.get("code"), str) else "") or str(err.get("type") or "")
    return reason, str(err.get("message") or "")


def _raise_for_status(r: httpx.Response, label: str) -> None:
    """Map a provider error to a ByokError, keeping the provider's own (scrubbed) reason."""
    reason, message = provider_error(r)
    detail = scrub(message)[:200].rstrip(". ")
    suffix = f": {detail}." if detail else "."
    if r.status_code in (401, 403) or reason in KEY_ERROR_REASONS or (
            r.status_code == 400 and "api key" in message.lower()):
        raise ByokError(400, "llm_key_rejected", f"{label} rejected this API key{suffix}")
    if r.status_code == 429:
        raise ByokError(429, "llm_rate_limited", f"{label} is rate limiting this key; try again soon.")
    raise ByokError(502, "llm_provider_error", f"{label} returned HTTP {r.status_code}{suffix}")


def _get(client: httpx.Client, url: str, provider: str, **kw: Any) -> Any:
    try:
        r = client.get(url, **kw)
    except httpx.HTTPError as e:
        raise ByokError(502, "llm_provider_unreachable",
                        f"Could not reach {PROVIDERS[provider].label}: {type(e).__name__}.") from e
    if r.status_code >= 400:
        _raise_for_status(r, PROVIDERS[provider].label)
    try:
        return r.json()
    except ValueError as e:
        raise ByokError(502, "llm_provider_error",
                        f"{PROVIDERS[provider].label} returned an unexpected response.") from e


def list_models(provider: str, api_key: str, timeout: float = 20.0,
                transport: httpx.BaseTransport | None = None) -> list[dict[str, Any]]:
    """[{id, label, free}] for models that can produce the JSON answers /ask needs."""
    if provider not in PROVIDERS:
        raise ByokError(422, "llm_provider_unknown", f"Unknown provider {provider[:30]!r}.")
    out: list[dict[str, Any]] = []
    with httpx.Client(timeout=timeout, transport=transport) as c:
        if provider == "gemini":
            body = _get(c, "https://generativelanguage.googleapis.com/v1beta/models", provider,
                        params={"pageSize": 1000}, headers={"x-goog-api-key": api_key})
            for m in body.get("models") or []:
                mid = str(m.get("name", "")).removeprefix("models/")
                if ("gemini" in mid and "generateContent" in (m.get("supportedGenerationMethods")
                                                               or []) and not _skip(mid)):
                    out.append({"id": mid, "label": m.get("displayName") or mid, "free": None})
        elif provider in ("groq", "openai"):
            url = ("https://api.groq.com/openai/v1/models" if provider == "groq"
                   else "https://api.openai.com/v1/models")
            body = _get(c, url, provider, headers={"authorization": f"Bearer {api_key}"})
            for m in body.get("data") or []:
                mid = str(m.get("id", ""))
                if not mid or _skip(mid) or m.get("active") is False:
                    continue
                if provider == "openai" and not re.match(r"^(gpt-|o\d|chatgpt-)", mid):
                    continue
                out.append({"id": mid, "label": mid, "free": None})
        elif provider == "anthropic":
            body = _get(c, "https://api.anthropic.com/v1/models", provider,
                        params={"limit": 1000},
                        headers={"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION})
            for m in body.get("data") or []:
                caps = m.get("capabilities") or {}
                so = caps.get("structured_outputs")
                if isinstance(so, dict) and so.get("supported") is False:
                    continue
                out.append({"id": str(m.get("id", "")), "label": m.get("display_name") or m.get("id"),
                            "free": None})
        else:  # openrouter: check the key, then list models that honour response_format
            _get(c, "https://openrouter.ai/api/v1/key", provider,
                 headers={"authorization": f"Bearer {api_key}"})
            body = _get(c, "https://openrouter.ai/api/v1/models", provider)
            for m in body.get("data") or []:
                params = m.get("supported_parameters") or []
                if "response_format" not in params and "structured_outputs" not in params:
                    continue
                price = m.get("pricing") or {}
                free = str(price.get("prompt")) == "0" and str(price.get("completion")) == "0"
                out.append({"id": str(m.get("id", "")), "label": m.get("name") or m.get("id"),
                            "free": free, "_schema": "structured_outputs" in params})
    out = [m for m in out if m["id"] and MODEL_RE.fullmatch(m["id"])]
    # Free models first (the page preselects the first one: never a paid model by default),
    # then models that take a JSON schema (fewer fallbacks), then by id.
    out.sort(key=lambda m: (m["free"] is False, not m.get("_schema", True), m["id"]))
    for m in out:
        m.pop("_schema", None)
    return out[:MAX_MODELS]


GeneratorFactory = Callable[[str, str, str], UserGenerator]
