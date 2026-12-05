"""FastAPI dependency for the answer generator (overridable in tests)."""

from __future__ import annotations

from app.ask.service import Generate
from app.llm.deps import get_llm


def get_generator() -> Generate:
    service, _ = get_llm()
    return service.generate
