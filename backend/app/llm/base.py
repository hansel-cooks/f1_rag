"""Provider-independent LLM interface.

Every provider takes an `LLMRequest` and returns an `LLMResponse` or raises one of the
`LLMError` subclasses below. The router decides from the error type whether to try the
next provider; callers never see provider-specific payloads or exceptions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class LLMRequest:
    system: str
    prompt: str
    # JSON Schema for structured output. None means free text.
    json_schema: dict[str, Any] | None = None
    schema_name: str = "response"
    max_output_tokens: int = 1024
    temperature: float = 0.0
    purpose: str = "unspecified"  # recorded in usage tracking, e.g. "ask", "extract"
    trace_id: str | None = None


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0  # as reported; may include reasoning/thinking tokens


@dataclass(frozen=True)
class LLMResponse:
    text: str
    data: dict[str, Any] | None
    provider: str
    model: str
    usage: TokenUsage
    latency_ms: float
    finish_reason: str | None = None
    attempts: list[str] = field(default_factory=list)  # providers tried, in order


class LLMProvider(Protocol):
    name: str
    model: str

    def generate(self, request: LLMRequest) -> LLMResponse: ...


# -- errors -------------------------------------------------------------------------------

class LLMError(RuntimeError):
    """Base class. `fallback` says whether the next provider should be tried."""

    fallback = True

    def __init__(self, message: str, provider: str = "", retry_after: float | None = None):
        super().__init__(message)
        self.provider = provider
        self.retry_after = retry_after


class NotConfiguredError(LLMError):
    """No API key or an invalid configuration. Skip this provider."""


class QuotaExhaustedError(LLMError):
    """Provider returned 429 / RESOURCE_EXHAUSTED, or a local budget cap was reached."""

    def __init__(self, message: str, provider: str = "", retry_after: float | None = None,
                 scope: str = "unknown", local: bool = False):
        super().__init__(message, provider, retry_after)
        self.scope = scope  # minute | day | unknown
        self.local = local  # True when our own cap stopped the call before sending


class ProviderUnavailableError(LLMError):
    """Timeout, network error or 5xx."""


class AuthError(LLMError):
    """401/403: bad or revoked key. Another provider may still work."""


class BlockedError(LLMError):
    """The provider refused the content (safety block). Do not retry elsewhere silently."""

    fallback = False


class InvalidResponseError(LLMError):
    """Output was not the requested JSON, or the request itself was rejected (400)."""

    fallback = False


class AllProvidersUnavailableError(LLMError):
    """Every configured provider failed or is out of quota."""

    def __init__(self, message: str, errors: list[LLMError], retry_after: float | None):
        super().__init__(message, "", retry_after)
        self.errors = errors
