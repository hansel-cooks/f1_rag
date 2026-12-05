"""Process-wide LLM service for the API (built once from settings)."""

from __future__ import annotations

from functools import lru_cache

from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.llm.factory import ProviderStatus, build_llm_service
from app.llm.service import LLMService


@lru_cache
def get_llm() -> tuple[LLMService, list[ProviderStatus]]:
    return build_llm_service(get_settings(), get_sessionmaker())
