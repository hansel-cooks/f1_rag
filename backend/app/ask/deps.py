"""FastAPI dependency for the answer generator (overridable in tests)."""

from __future__ import annotations

from app.ask.service import Generate
from app.core.config import get_settings
from app.llm.base import LLMRequest, LLMResponse, NotConfiguredError
from app.llm.deps import get_llm


def _no_server_llm(_: LLMRequest) -> LLMResponse:
    raise NotConfiguredError("No language model is connected", "none")


def get_generator() -> Generate:
    # LLM_BYOK=required: the server's own keys are never used, so the service is not built.
    if get_settings().llm_byok == "required":
        return _no_server_llm
    service, _ = get_llm()
    return service.generate
