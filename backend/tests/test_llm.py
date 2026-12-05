"""LLM layer tests. All HTTP is mocked; no request leaves the machine."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.db.models import LLMCall
from app.db.session import make_engine
from app.llm.base import (
    AllProvidersUnavailableError,
    AuthError,
    BlockedError,
    InvalidResponseError,
    LLMRequest,
    ProviderUnavailableError,
    QuotaExhaustedError,
)
from app.llm.factory import build_llm_service
from app.llm.fake import FakeProvider
from app.llm.gemini import GeminiProvider
from app.llm.groq import GroqProvider, _seconds, strict_compatible
from app.llm.service import PACIFIC, Limits, LLMService, ProviderSlot

GEMINI_KEY = "test-gemini-key-SHOULD-NOT-LEAK"
GROQ_KEY = "test-groq-key-SHOULD-NOT-LEAK"
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answer"],
          "properties": {"answer": {"type": "string"}}}
REQ = LLMRequest(system="sys", prompt="What happened?", json_schema=SCHEMA,
                 max_output_tokens=100, purpose="test")


def gemini_ok(text='{"answer": "x"}', finish="STOP"):
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "thinking...", "thought": True},
                                              {"text": text}]}, "finishReason": finish}],
        "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5,
                          "thoughtsTokenCount": 3, "totalTokenCount": 20},
        "modelVersion": "gemini-3.8-flash"})


def groq_ok(text='{"answer": "y"}'):
    return httpx.Response(200, json={
        "model": "openai/gpt-oss-20b",
        "choices": [{"message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}})


class Recorder:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return r


# -- Gemini --------------------------------------------------------------------------------

def test_gemini_request_shape_and_key_in_header():
    rec = Recorder(gemini_ok())
    p = GeminiProvider(GEMINI_KEY, "gemini-3.8-flash", transport=httpx.MockTransport(rec))
    resp = p.generate(REQ)
    sent = rec.requests[0]
    assert sent.url.path.endswith("/v1beta/models/gemini-3.8-flash:generateContent")
    assert "key=" not in str(sent.url) and GEMINI_KEY not in str(sent.url)
    assert sent.headers["x-goog-api-key"] == GEMINI_KEY
    body = json.loads(sent.content)
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    assert body["contents"][0] == {"role": "user", "parts": [{"text": "What happened?"}]}
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseJsonSchema"] == SCHEMA
    assert body["generationConfig"]["maxOutputTokens"] == 100
    assert resp.data == {"answer": "x"}  # thought parts excluded
    assert (resp.usage.input_tokens, resp.usage.output_tokens, resp.usage.total_tokens) == (
        12, 8, 20)


def test_gemini_429_daily_quota_details():
    body = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota",
                      "details": [
                          {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                           "violations": [{"quotaId": "GenerateRequestsPerDayPerProject"}]},
                          {"@type": "type.googleapis.com/google.rpc.RetryInfo",
                           "retryDelay": "41s"}]}}
    p = GeminiProvider(GEMINI_KEY, "gemini-3.8-flash",
                       transport=httpx.MockTransport(lambda r: httpx.Response(429, json=body)))
    with pytest.raises(QuotaExhaustedError) as ei:
        p.generate(REQ)
    assert ei.value.scope == "day" and ei.value.retry_after == 41.0


@pytest.mark.parametrize("response,exc", [
    (httpx.Response(401, json={}), AuthError),
    (httpx.Response(503, json={}), ProviderUnavailableError),
    (httpx.Response(400, json={"error": {"message": "bad schema"}}), InvalidResponseError),
    (httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}), BlockedError),
])
def test_gemini_error_mapping(response, exc):
    p = GeminiProvider(GEMINI_KEY, "m", transport=httpx.MockTransport(lambda r: response))
    with pytest.raises(exc):
        p.generate(REQ)


def test_gemini_truncated_and_non_json_output():
    for resp in (gemini_ok(finish="MAX_TOKENS"), gemini_ok(text="not json")):
        p = GeminiProvider(GEMINI_KEY, "m", transport=httpx.MockTransport(lambda r, x=resp: x))
        with pytest.raises(InvalidResponseError):
            p.generate(REQ)


# -- Groq ----------------------------------------------------------------------------------

def test_groq_request_shape_strict_schema():
    rec = Recorder(groq_ok())
    p = GroqProvider(GROQ_KEY, "openai/gpt-oss-20b", transport=httpx.MockTransport(rec))
    resp = p.generate(REQ)
    sent = rec.requests[0]
    assert sent.url.path == "/openai/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {GROQ_KEY}"
    body = json.loads(sent.content)
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["max_completion_tokens"] == 100
    assert "service_tier" not in body  # paid tiers are never requested
    assert resp.data == {"answer": "y"} and resp.usage.total_tokens == 13


def test_groq_non_schema_model_uses_json_mode_with_instructions():
    rec = Recorder(groq_ok())
    GroqProvider(GROQ_KEY, "llama-other", transport=httpx.MockTransport(rec)).generate(REQ)
    body = json.loads(rec.requests[0].content)
    assert body["response_format"] == {"type": "json_object"}
    assert "JSON Schema" in body["messages"][0]["content"]


def test_groq_429_scopes():
    day = httpx.Response(429, headers={"retry-after": "5", "x-ratelimit-remaining-requests": "0",
                                       "x-ratelimit-reset-requests": "2m59.5s"}, json={})
    minute = httpx.Response(429, headers={"retry-after": "7",
                                          "x-ratelimit-remaining-requests": "12"}, json={})
    for resp, scope, retry in ((day, "day", 179.5), (minute, "minute", 7.0)):
        p = GroqProvider(GROQ_KEY, "openai/gpt-oss-20b",
                         transport=httpx.MockTransport(lambda r, x=resp: x))
        with pytest.raises(QuotaExhaustedError) as ei:
            p.generate(REQ)
        assert (ei.value.scope, ei.value.retry_after) == (scope, retry)


def test_strict_compatibility_and_durations():
    assert strict_compatible(SCHEMA)
    assert not strict_compatible({"type": "object", "properties": {"a": {"type": "string"}}})
    assert _seconds("7.66s") == pytest.approx(7.66)
    assert _seconds("2m59.56s") == pytest.approx(179.56)
    assert _seconds("1h2m3s") == 3723
    assert _seconds("250ms") == pytest.approx(0.25)
    assert _seconds("12") == 12 and _seconds("bad!") is None


# -- service: fallback, caps, cooldowns, tracking -------------------------------------------

@pytest.fixture
def sessions(db_url):
    engine = make_engine(db_url)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


BIG = Limits(1000, 1000, 10**7, 10**8)


def service(sessions, gem_rec, groq_rec, clock, gem_limits=BIG, groq_limits=BIG):
    slots = [
        ProviderSlot(GeminiProvider(GEMINI_KEY, "gemini-3.8-flash",
                                    transport=httpx.MockTransport(gem_rec)),
                     Limits(gem_limits.rpm, gem_limits.rpd, gem_limits.tpm, gem_limits.tpd,
                            PACIFIC)),
        ProviderSlot(GroqProvider(GROQ_KEY, "openai/gpt-oss-20b",
                                  transport=httpx.MockTransport(groq_rec)), groq_limits),
    ]
    return LLMService(slots, sessions, clock)


def test_primary_used_and_usage_recorded(sessions):
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    gem, groq = Recorder(gemini_ok()), Recorder(groq_ok())
    resp = service(sessions, gem, groq, clock).generate(REQ)
    assert resp.provider == "gemini" and resp.attempts == ["gemini"] and not groq.requests
    with sessions() as db:
        row = db.scalars(select(LLMCall)).one()
    assert (row.status, row.input_tokens, row.output_tokens, row.total_tokens) == (
        "ok", 12, 8, 20)
    assert row.purpose == "test" and row.estimated_tokens == 0 and len(row.prompt_sha256) == 64


def test_quota_exhaustion_falls_back_and_cools_down(sessions):
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    gem = Recorder(httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}}))
    groq = Recorder(groq_ok())
    svc = service(sessions, gem, groq, clock)
    r1 = svc.generate(REQ)
    assert r1.provider == "groq" and r1.attempts == ["gemini", "groq"]
    # Gemini is now in cooldown: the next call must not even be sent to it.
    r2 = svc.generate(REQ)
    assert r2.provider == "groq" and len(gem.requests) == 1
    # After the default cooldown, Gemini is tried again.
    clock.now += timedelta(seconds=61)
    gem.responses = [gemini_ok()]
    assert svc.generate(REQ).provider == "gemini"
    with sessions() as db:
        statuses = [r.status for r in db.scalars(select(LLMCall).order_by(LLMCall.id))]
    assert statuses == ["quota_exhausted", "ok", "local_cap", "ok", "ok"]


def test_daily_quota_without_retry_cools_until_pacific_midnight(sessions):
    # 2026-12-05 20:00 UTC = 12:00 PST; next reset 2026-12-06 00:00 PST = 08:00 UTC.
    clock = Clock(datetime(2026, 12, 5, 20, tzinfo=UTC))
    body = {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                   "violations": [{"quotaId": "RequestsPerDay"}]}]}}
    svc = service(sessions, Recorder(httpx.Response(429, json=body)), Recorder(groq_ok()),
                  clock)
    svc.generate(REQ)
    with sessions() as db:
        until = db.scalar(select(LLMCall.retry_until).where(LLMCall.provider == "gemini"))
    assert until.replace(tzinfo=None) == datetime(2026, 12, 6, 8, 0)


def test_local_rpm_and_daily_caps(sessions):
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    gem, groq = Recorder(gemini_ok()), Recorder(groq_ok())
    svc = service(sessions, gem, groq, clock, gem_limits=Limits(2, 3, 10**7, 10**8),
                  groq_limits=Limits(1, 1, 10**7, 10**8))
    assert [svc.generate(REQ).provider for _ in range(3)] == ["gemini", "gemini", "groq"]
    assert len(gem.requests) == 2  # third call stopped locally (rpm=2), never sent
    clock.now += timedelta(minutes=2)
    assert svc.generate(REQ).provider == "gemini"  # 3rd gemini request today (rpd=3)
    clock.now += timedelta(minutes=2)
    with pytest.raises(AllProvidersUnavailableError) as ei:
        svc.generate(REQ)  # gemini rpd and groq rpd both used up
    assert ei.value.retry_after and ei.value.retry_after > 60
    assert len(gem.requests) == 3 and len(groq.requests) == 1


def test_local_token_cap_uses_estimate(sessions):
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    gem = Recorder(gemini_ok())
    svc = service(sessions, gem, Recorder(groq_ok()), clock,
                  gem_limits=Limits(100, 100, 50, 10**8))  # tpm 50 < estimate (~103)
    assert svc.generate(REQ).provider == "groq" and not gem.requests


def test_blocked_content_does_not_fall_back(sessions):
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    groq = Recorder(groq_ok())
    svc = service(sessions, Recorder(httpx.Response(
        200, json={"promptFeedback": {"blockReason": "SAFETY"}})), groq, clock)
    with pytest.raises(BlockedError):
        svc.generate(REQ)
    assert not groq.requests


def test_all_down_raises_with_errors(sessions):
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    svc = service(sessions, Recorder(httpx.Response(503, json={})),
                  Recorder(httpx.Response(429, headers={"retry-after": "9"}, json={})), clock)
    with pytest.raises(AllProvidersUnavailableError) as ei:
        svc.generate(REQ)
    assert [type(e).__name__ for e in ei.value.errors] == ["ProviderUnavailableError",
                                                           "QuotaExhaustedError"]
    assert ei.value.retry_after == 9


def test_keys_never_logged_or_stored(sessions, caplog):
    caplog.set_level(logging.DEBUG)
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    svc = service(sessions, Recorder(httpx.Response(401, json={})),
                  Recorder(httpx.Response(429, json={})), clock)
    with pytest.raises(AllProvidersUnavailableError) as ei:
        svc.generate(REQ)
    blob = caplog.text + str(ei.value) + json.dumps(svc.usage(), default=str)
    with sessions() as db:
        blob += " ".join(f"{r.error} {r.model}" for r in db.scalars(select(LLMCall)))
    assert GEMINI_KEY not in blob and GROQ_KEY not in blob
    assert GEMINI_KEY not in repr(Settings(gemini_api_key=GEMINI_KEY))


def test_usage_report(sessions):
    clock = Clock(datetime(2026, 12, 5, 12, tzinfo=UTC))
    svc = service(sessions, Recorder(gemini_ok()), Recorder(groq_ok()), clock)
    svc.generate(REQ)
    gem = svc.usage()[0]
    assert gem["requests_today"] == 1 and gem["tokens_today"] == 20
    assert gem["input_tokens_today"] == 12 and gem["output_tokens_today"] == 8
    assert gem["remaining_today"]["requests"] == 999
    assert gem["calls_by_status_today"] == {"ok": 1}


def test_fake_provider_is_deterministic():
    p = FakeProvider()
    a, b = p.generate(REQ), p.generate(REQ)
    assert a.data == b.data and set(a.data) == {"answer"}


# -- factory: configuration and the no-paid-usage policy ------------------------------------

def test_factory_order_keys_and_paid_guard(sessions):
    s = Settings(llm_provider="gemini", llm_fallbacks="groq, gemini, fake",
                 gemini_api_key=GEMINI_KEY, groq_api_key="")
    svc, statuses = build_llm_service(s, sessions)
    assert [(x.name, x.enabled) for x in statuses] == [("gemini", True), ("groq", False),
                                                       ("fake", True)]
    assert "GROQ_API_KEY is not set" in statuses[1].reason
    assert [sl.provider.name for sl in svc.slots] == ["gemini", "fake"]

    paid = Settings(llm_provider="gemini", gemini_api_key=GEMINI_KEY,
                    gemini_model="gemini-4-carbon")
    _, st = build_llm_service(paid, sessions)
    assert not st[0].enabled and "LLM_ALLOW_PAID" in st[0].reason
    _, st = build_llm_service(paid.model_copy(update={"llm_allow_paid": True}), sessions)
    assert st[0].enabled

    zero = Settings(llm_provider="groq", groq_api_key=GROQ_KEY, groq_rpd=0)
    _, st = build_llm_service(zero, sessions)
    assert not st[0].enabled and "caps must be positive" in st[0].reason


def test_spec_generic_key_applies_to_primary_only(sessions):
    s = Settings(llm_provider="groq", llm_fallbacks="gemini", llm_api_key=GROQ_KEY)
    _, st = build_llm_service(s, sessions)
    assert [(x.name, x.enabled) for x in st] == [("groq", True), ("gemini", False)]


@pytest.mark.parametrize("key,sensitive", [
    ("api_key", True), ("GEMINI_API_KEY", True), ("authorization", True), ("password", True),
    ("access_token", True), ("token", True), ("x_key", True),
    ("input_tokens", False), ("output_tokens", False), ("tokens_today", False),
    ("provider", False), ("model", False),
])
def test_log_redaction(key, sensitive):
    from app.core.logging import is_sensitive
    assert is_sensitive(key) is sensitive
