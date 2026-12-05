"""LLM routing: local budget caps, usage tracking, quota cooldowns and provider fallback.

Flow for one request:
  for each provider in order (primary, then fallbacks):
    - skip it if a recent 429 put it in cooldown, or a local cap would be exceeded
    - reserve the call (an `in_flight` row with estimated tokens), then send it
    - record actual token usage and the outcome on that row
    - quota/unavailable/auth errors -> try the next provider
    - blocked content / invalid output -> stop: retrying elsewhere could hide a problem
  if every provider fails -> AllProvidersUnavailableError carrying the soonest retry time

Caps and cooldowns are read from the llm_calls table, so they hold across restarts and
across processes (API and CLI). A per-process lock covers check-and-reserve; two separate
processes racing can overshoot a cap by at most one call each.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import log
from app.db.models import LLMCall
from app.llm.base import (
    AllProvidersUnavailableError,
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

logger = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")
DEFAULT_COOLDOWN = timedelta(seconds=60)
UNAVAILABLE_COOLDOWN = timedelta(seconds=30)


@dataclass(frozen=True)
class Limits:
    rpm: int
    rpd: int
    tpm: int
    tpd: int
    # Where the provider's daily quota resets. None: use a rolling 24 h window.
    day_reset_tz: ZoneInfo | None = None


@dataclass
class ProviderSlot:
    provider: LLMProvider
    limits: Limits


def estimate_tokens(req: LLMRequest) -> int:
    """Rough pre-call estimate (≈4 chars/token) plus the output allowance."""
    return (len(req.system) + len(req.prompt)) // 4 + req.max_output_tokens


def _aware(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; everything is stored as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class LLMService:
    def __init__(self, slots: list[ProviderSlot], sessions: sessionmaker[Session],
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.slots = slots
        self.sessions = sessions
        self.clock = clock
        self._lock = threading.Lock()

    # -- windows -------------------------------------------------------------------------
    def day_start(self, limits: Limits, now: datetime) -> datetime:
        if limits.day_reset_tz is None:
            return now - timedelta(days=1)
        local = now.astimezone(limits.day_reset_tz)
        return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)

    def next_day_reset(self, limits: Limits, now: datetime) -> datetime:
        if limits.day_reset_tz is None:
            return now + timedelta(days=1)
        return self.day_start(limits, now) + timedelta(days=1)

    def _window(self, db: Session, provider: str, since: datetime) -> tuple[int, int]:
        """(requests sent, tokens used or reserved) since `since`."""
        # A finished call has estimated_tokens=0; an in-flight one has total_tokens=0.
        tokens = func.coalesce(func.sum(LLMCall.total_tokens + LLMCall.estimated_tokens), 0)
        row = db.execute(select(func.count(), tokens).where(
            LLMCall.provider == provider, LLMCall.sent.is_(True),
            LLMCall.created_at >= since)).one()
        return int(row[0]), int(row[1])

    def cooldown_until(self, db: Session, provider: str, now: datetime) -> datetime | None:
        until = _aware(db.scalar(select(func.max(LLMCall.retry_until)).where(
            LLMCall.provider == provider)))
        return until if until and until > now else None

    def check_budget(self, db: Session, slot: ProviderSlot, est: int,
                     now: datetime) -> QuotaExhaustedError | None:
        name, lim = slot.provider.name, slot.limits
        until = self.cooldown_until(db, name, now)
        if until:
            return QuotaExhaustedError(f"{name} is cooling down after a quota error",
                                       name, (until - now).total_seconds(), "cooldown",
                                       local=True)
        m_req, m_tok = self._window(db, name, now - timedelta(minutes=1))
        if m_req + 1 > lim.rpm or m_tok + est > lim.tpm:
            return QuotaExhaustedError(f"{name} local per-minute cap reached", name, 60.0,
                                       "minute", local=True)
        day0 = self.day_start(lim, now)
        d_req, d_tok = self._window(db, name, day0)
        if d_req + 1 > lim.rpd or d_tok + est > lim.tpd:
            reset = self.next_day_reset(lim, now)
            return QuotaExhaustedError(f"{name} local daily cap reached", name,
                                       (reset - now).total_seconds(), "day", local=True)
        return None

    # -- main entry ----------------------------------------------------------------------
    def generate(self, request: LLMRequest) -> LLMResponse:
        if not self.slots:
            raise AllProvidersUnavailableError("no LLM provider is configured", [], None)
        errors: list[LLMError] = []
        attempts: list[str] = []
        prompt_hash = hashlib.sha256((request.system + "\n" + request.prompt).encode()
                                     ).hexdigest()
        est = estimate_tokens(request)

        for slot in self.slots:
            name, model = slot.provider.name, slot.provider.model
            attempts.append(name)
            with self._lock, self.sessions() as db:
                now = self.clock()
                capped = self.check_budget(db, slot, est, now)
                row = LLMCall(created_at=now, provider=name, model=model,
                              purpose=request.purpose, trace_id=request.trace_id,
                              prompt_sha256=prompt_hash, estimated_tokens=est,
                              input_tokens=0, output_tokens=0, total_tokens=0,
                              status="local_cap" if capped else "in_flight",
                              sent=capped is None,
                              error=str(capped) if capped else None)
                db.add(row)
                db.commit()
                row_id = row.id
            if capped:
                log(logger, logging.WARNING, "llm provider skipped", provider=name,
                    reason=str(capped), scope=capped.scope)
                errors.append(capped)
                continue

            try:
                resp = slot.provider.generate(request)
            except LLMError as e:
                self._finish(row_id, e)
                errors.append(e)
                log(logger, logging.WARNING, "llm call failed", provider=name,
                    error_type=type(e).__name__, error=str(e)[:200])
                if not e.fallback:
                    raise
                continue
            self._finish(row_id, None, resp)
            log(logger, logging.INFO, "llm call ok", provider=name, model=resp.model,
                purpose=request.purpose, input_tokens=resp.usage.input_tokens,
                output_tokens=resp.usage.output_tokens, ms=round(resp.latency_ms))
            return LLMResponse(**{**resp.__dict__, "attempts": attempts})

        retry = min((e.retry_after for e in errors if e.retry_after), default=None)
        raise AllProvidersUnavailableError(
            "no LLM provider is available right now: "
            + "; ".join(f"{e.provider or '?'}: {e}" for e in errors), errors, retry)

    def _finish(self, row_id: int, err: LLMError | None,
                resp: LLMResponse | None = None) -> None:
        with self.sessions() as db:
            row = db.get(LLMCall, row_id)
            assert row is not None
            now = self.clock()
            if resp is not None:
                row.status = "ok"
                row.input_tokens = resp.usage.input_tokens
                row.output_tokens = resp.usage.output_tokens
                row.total_tokens = resp.usage.total_tokens or (
                    resp.usage.input_tokens + resp.usage.output_tokens)
                row.estimated_tokens = 0  # actual usage replaces the reservation
                row.latency_ms = resp.latency_ms
                row.model = resp.model
            else:
                assert err is not None
                row.status = {
                    QuotaExhaustedError: "quota_exhausted", ProviderUnavailableError:
                    "unavailable", AuthError: "auth_error", BlockedError: "blocked",
                    InvalidResponseError: "invalid", NotConfiguredError: "not_configured",
                }.get(type(err), "error")
                row.error = str(err)[:500]
                row.estimated_tokens = 0
                if isinstance(err, QuotaExhaustedError):
                    slot = next(s for s in self.slots if s.provider.name == row.provider)
                    if err.scope == "day" and not err.retry_after:
                        row.retry_until = self.next_day_reset(slot.limits, now)
                    else:
                        row.retry_until = now + (timedelta(seconds=err.retry_after)
                                                 if err.retry_after else DEFAULT_COOLDOWN)
                elif isinstance(err, ProviderUnavailableError):
                    row.retry_until = now + UNAVAILABLE_COOLDOWN
            db.commit()

    # -- reporting -----------------------------------------------------------------------
    def usage(self) -> list[dict[str, object]]:
        out: list[dict[str, object]] = []
        with self.sessions() as db:
            now = self.clock()
            for slot in self.slots:
                name, lim = slot.provider.name, slot.limits
                day0 = self.day_start(lim, now)
                m_req, m_tok = self._window(db, name, now - timedelta(minutes=1))
                d_req, d_tok = self._window(db, name, day0)
                in_tok, out_tok = db.execute(select(
                    func.coalesce(func.sum(LLMCall.input_tokens), 0),
                    func.coalesce(func.sum(LLMCall.output_tokens), 0)).where(
                    LLMCall.provider == name, LLMCall.created_at >= day0)).one()
                by_status = dict(db.execute(select(LLMCall.status, func.count()).where(
                    LLMCall.provider == name, LLMCall.created_at >= day0)
                    .group_by(LLMCall.status)).all())
                until = self.cooldown_until(db, name, now)
                out.append({
                    "provider": name, "model": slot.provider.model,
                    "window_start": day0,
                    "requests_today": d_req, "tokens_today": d_tok,
                    "input_tokens_today": int(in_tok), "output_tokens_today": int(out_tok),
                    "requests_last_minute": m_req, "tokens_last_minute": m_tok,
                    "caps": {"rpm": lim.rpm, "rpd": lim.rpd, "tpm": lim.tpm, "tpd": lim.tpd},
                    "remaining_today": {"requests": max(0, lim.rpd - d_req),
                                        "tokens": max(0, lim.tpd - d_tok)},
                    "calls_by_status_today": by_status,
                    "cooldown_until": until,
                })
        return out
