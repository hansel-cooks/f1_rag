"""Builds the LLM service from settings, enforcing the no-paid-usage policy."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.logging import log
from app.llm.base import LLMProvider, NotConfiguredError
from app.llm.fake import FakeProvider
from app.llm.gemini import FREE_TIER_MODELS, GeminiProvider
from app.llm.groq import GroqProvider
from app.llm.service import PACIFIC, Limits, LLMService, ProviderSlot

logger = logging.getLogger(__name__)
KNOWN = ("gemini", "groq", "fake")


@dataclass
class ProviderStatus:
    name: str
    model: str
    enabled: bool
    reason: str | None


def _order(settings: Settings) -> list[str]:
    names = [settings.llm_provider.strip().lower()]
    names += [n.strip().lower() for n in settings.llm_fallbacks.split(",") if n.strip()]
    seen: list[str] = []
    for n in names:
        if n and n not in seen:
            seen.append(n)
    return seen


def _build_one(name: str, settings: Settings, primary: bool,
               transports: dict[str, httpx.BaseTransport] | None) -> tuple[LLMProvider, Limits]:
    t = (transports or {}).get(name)
    generic_key = settings.llm_api_key.get_secret_value() if primary else ""
    if name == "gemini":
        model = (settings.llm_model if primary and settings.llm_model else settings.gemini_model)
        if not settings.llm_allow_paid and model not in FREE_TIER_MODELS:
            raise NotConfiguredError(
                f"model {model!r} is not on the Gemini free-tier list; set LLM_ALLOW_PAID=true "
                "only if you intend to pay", name)
        key = settings.gemini_api_key.get_secret_value() or generic_key
        lim = Limits(settings.gemini_rpm, settings.gemini_rpd, settings.gemini_tpm,
                     settings.gemini_tpd, day_reset_tz=PACIFIC)
        return GeminiProvider(key, model, settings.llm_timeout, t,
                              thinking_level=settings.gemini_thinking_level), lim
    if name == "groq":
        model = settings.llm_model if primary and settings.llm_model else settings.groq_model
        key = settings.groq_api_key.get_secret_value() or generic_key
        lim = Limits(settings.groq_rpm, settings.groq_rpd, settings.groq_tpm, settings.groq_tpd)
        return GroqProvider(key, model, settings.llm_timeout, t), lim
    if name == "fake":
        big = 10**9
        return FakeProvider(), Limits(big, big, big, big)
    raise NotConfiguredError(f"unknown LLM provider {name!r} (known: {', '.join(KNOWN)})", name)


def build_llm_service(settings: Settings, sessions: sessionmaker[Session],
                      transports: dict[str, httpx.BaseTransport] | None = None,
                      ) -> tuple[LLMService, list[ProviderStatus]]:
    """Returns the service (only usable providers) and a status line for every one listed."""
    slots: list[ProviderSlot] = []
    statuses: list[ProviderStatus] = []
    for i, name in enumerate(_order(settings)):
        try:
            provider, limits = _build_one(name, settings, i == 0, transports)
            if not settings.llm_allow_paid and min(limits.rpm, limits.rpd, limits.tpm,
                                                   limits.tpd) <= 0:
                raise NotConfiguredError("caps must be positive while LLM_ALLOW_PAID=false",
                                         name)
            slots.append(ProviderSlot(provider, limits))
            statuses.append(ProviderStatus(name, provider.model, True, None))
        except NotConfiguredError as e:
            statuses.append(ProviderStatus(name, "", False, str(e)))
            log(logger, logging.WARNING, "llm provider disabled", provider=name, reason=str(e))
    return LLMService(slots, sessions), statuses
