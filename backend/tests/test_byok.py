"""Bring-your-own-key LLM access (offline: every provider call goes to a mock transport).

Covers the request shape per provider, fixed endpoints, key scrubbing, per-request isolation,
no fallback to the server's keys, and that a key never reaches logs, the database or a response.
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import AskTrace, LLMCall
from app.llm.anthropic import AnthropicProvider
from app.llm.base import (
    AuthError,
    BlockedError,
    InvalidResponseError,
    LLMRequest,
    ProviderUnavailableError,
    QuotaExhaustedError,
)
from app.llm.byok import (
    PROVIDERS,
    ByokError,
    UserGenerator,
    build_user_provider,
    list_models,
    scrub,
)
from app.llm.openai_compat import OpenAIProvider, OpenRouterProvider
from tests.test_ask import api  # noqa: F401 - pytest fixture
from tests.test_retrieval import loaded  # noqa: F401 - pytest fixture

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["a"],
          "properties": {"a": {"type": "string"}}}
REQ = LLMRequest(system="sys", prompt="question", json_schema=SCHEMA, schema_name="answer",
                 max_output_tokens=4096, purpose="ask", trace_id="t1")
OPENAI_KEY = "sk-user-openai-0123456789abcdef"
CLAUDE_KEY = "sk-ant-user-claude-0123456789abcdef"
ANSWER = {"status": "answered", "missing_information": "",
          "claims": [{"text": "Something happened.", "evidence_ids": ["E1"]}]}


def _chat(content: object, finish: str = "stop", **extra: object) -> httpx.Response:
    return httpx.Response(200, json={
        "model": "m", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "choices": [{"finish_reason": finish, "message": {"content": json.dumps(content),
                                                          **extra}}]})


def _claude(content: object, stop: str = "end_turn") -> httpx.Response:
    return httpx.Response(200, json={
        "model": "claude-x", "stop_reason": stop, "usage": {"input_tokens": 7, "output_tokens": 3},
        "content": [{"type": "thinking", "thinking": ""},
                    {"type": "text", "text": json.dumps(content)}]})


# -- providers -------------------------------------------------------------------------------

def test_openai_request_shape():
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return _chat({"a": "x"})

    resp = OpenAIProvider(OPENAI_KEY, "gpt-test", transport=httpx.MockTransport(handler)).generate(REQ)
    r = seen[0]
    body = json.loads(r.content)
    assert str(r.url) == "https://api.openai.com/v1/chat/completions"
    assert r.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert "temperature" not in body and body["max_completion_tokens"] == 4096
    assert body["response_format"]["json_schema"]["strict"] is True
    assert resp.data == {"a": "x"} and resp.usage.total_tokens == 15


def test_openrouter_requires_parameter_support():
    seen: list[httpx.Request] = []
    p = OpenRouterProvider(OPENAI_KEY, "vendor/model:free", transport=httpx.MockTransport(
        lambda r: seen.append(r) or _chat({"a": "x"})))
    p.generate(REQ)
    body = json.loads(seen[0].content)
    assert seen[0].url.host == "openrouter.ai"
    assert body["provider"] == {"require_parameters": True} and body["model"] == "vendor/model:free"


def test_openrouter_falls_back_to_json_mode_when_no_endpoint_takes_a_schema():
    # aion-labs/aion-2.0 (2026-12-06): supports response_format but not a JSON schema, and only
    # max_tokens; OpenRouter answers 404 "No endpoints found ..." to the schema form
    seen: list[dict] = []
    no_endpoint = httpx.Response(404, json={"error": {"message": "No endpoints found that can "
                                                      "handle the requested parameters."}})

    def handler(r: httpx.Request) -> httpx.Response:
        body = json.loads(r.content)
        seen.append(body)
        if body["response_format"]["type"] == "json_schema":
            return no_endpoint
        fenced = '```json\n{"a": "x"}\n```'  # fenced output is accepted
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": fenced}}]})

    p = OpenRouterProvider(OPENAI_KEY, "vendor/model", transport=httpx.MockTransport(handler))
    assert p.generate(REQ).data == {"a": "x"}
    assert "max_tokens" in seen[0] and "max_completion_tokens" not in seen[0]
    assert seen[1]["response_format"] == {"type": "json_object"}
    assert "JSON Schema" in seen[1]["messages"][0]["content"]
    p.generate(REQ)  # the provider remembers: no second schema attempt
    assert len(seen) == 3 and seen[2]["response_format"] == {"type": "json_object"}

    always = OpenRouterProvider(OPENAI_KEY, "vendor/model", transport=httpx.MockTransport(
        lambda r: no_endpoint))
    with pytest.raises(InvalidResponseError, match="choose another model"):
        always.generate(REQ)


@pytest.mark.parametrize("response,exc", [
    (httpx.Response(401, json={"error": {"message": "bad key"}}), AuthError),
    (httpx.Response(429, headers={"retry-after": "7"}, json={}), QuotaExhaustedError),
    (httpx.Response(402, json={}), QuotaExhaustedError),
    (httpx.Response(503, json={}), ProviderUnavailableError),
    (httpx.Response(400, json={"error": {"message": "no such model"}}), InvalidResponseError),
    (_chat({"a": "x"}, finish="length"), InvalidResponseError),
    (_chat(None, refusal="I can't help"), BlockedError),
])
def test_openai_error_mapping(response, exc):
    p = OpenAIProvider(OPENAI_KEY, "gpt-test", transport=httpx.MockTransport(lambda r: response))
    with pytest.raises(exc) as e:
        p.generate(REQ)
    if exc is QuotaExhaustedError and response.status_code == 429:
        assert e.value.retry_after == 7


def test_anthropic_request_shape_and_stop_reasons():
    seen: list[httpx.Request] = []
    p = AnthropicProvider(CLAUDE_KEY, "claude-opus-5-5", transport=httpx.MockTransport(
        lambda r: seen.append(r) or _claude({"a": "x"})))
    resp = p.generate(REQ)
    r, body = seen[0], json.loads(seen[0].content)
    assert str(r.url) == "https://api.anthropic.com/v1/messages"
    assert r.headers["x-api-key"] == CLAUDE_KEY and "authorization" not in r.headers
    assert r.headers["anthropic-version"] == "2026-10-21"
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    assert "temperature" not in body and body["max_tokens"] >= 16000 and body["system"] == "sys"
    assert resp.data == {"a": "x"} and resp.usage.total_tokens == 10  # thinking block ignored

    for response, exc in [(_claude({"a": 1}, stop="refusal"), BlockedError),
                          (_claude({"a": 1}, stop="max_tokens"), InvalidResponseError),
                          (httpx.Response(529, json={}), ProviderUnavailableError),
                          (httpx.Response(403, json={}), AuthError),
                          (httpx.Response(429, json={}), QuotaExhaustedError)]:
        q = AnthropicProvider(CLAUDE_KEY, "m", transport=httpx.MockTransport(
            lambda req, x=response: x))
        with pytest.raises(exc):
            q.generate(REQ)


def test_fixed_endpoints_and_model_names():
    hosts = {}
    for pid in PROVIDERS:
        p = build_user_provider(pid, "model-1", "k" * 20, 5.0)
        hosts[pid] = p._client.base_url.host  # type: ignore[attr-defined]
        assert hosts[pid] == PROVIDERS[pid].host
    for pid, bad in [("gemini", "../models/x"), ("gemini", "a/b"), ("gemini", "m?key=1"),
                     ("openai", "a..b"), ("openai", "http://evil.example/x"), ("groq", " ")]:
        with pytest.raises(ByokError) as e:
            build_user_provider(pid, bad, "k" * 20, 5.0)
        assert e.value.code == "llm_model_invalid"
    with pytest.raises(ByokError):
        build_user_provider("evil", "m", "k" * 20, 5.0)


def test_scrub_removes_keys():
    assert OPENAI_KEY not in scrub(f"Incorrect API key provided: {OPENAI_KEY}", OPENAI_KEY)
    assert "AIza" not in scrub("key AIzaSyA1234567890abcdefghijk leaked")
    assert scrub("gsk_abcdefghijk1234 and sk-ant-api03-xyzxyzxyz") == "*** and ***"


# -- per-request generator ------------------------------------------------------------------

def test_user_generator_records_usage_without_the_key(db):
    from sqlalchemy.orm import sessionmaker

    sessions = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    leak = httpx.Response(400, json={"error": {"message": f"Bad key {OPENAI_KEY} for model"}})
    gen = UserGenerator(OpenAIProvider(OPENAI_KEY, "gpt-test",
                                       transport=httpx.MockTransport(lambda r: leak)),
                        OPENAI_KEY, sessions)
    with pytest.raises(InvalidResponseError) as e:
        gen(REQ)
    assert OPENAI_KEY not in str(e.value)
    ok = UserGenerator(OpenAIProvider(OPENAI_KEY, "gpt-test",
                                      transport=httpx.MockTransport(lambda r: _chat({"a": "x"}))),
                       OPENAI_KEY, sessions)
    assert ok(REQ).attempts == ["openai"]
    rows = db.scalars(select(LLMCall).order_by(LLMCall.id)).all()
    assert [(r.provider, r.status) for r in rows] == [("user:openai", "invalid"),
                                                      ("user:openai", "ok")]
    assert rows[1].total_tokens == 15 and rows[0].retry_until is None  # no shared cooldowns
    assert all(OPENAI_KEY not in (r.error or "") for r in rows)


def test_list_models_filters_and_checks_the_key():
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "api.openai.com":
            assert r.headers["authorization"] == f"Bearer {OPENAI_KEY}"
            return httpx.Response(200, json={"data": [
                {"id": "gpt-test"}, {"id": "text-embedding-3"}, {"id": "whisper-1"},
                {"id": "o9-mini"}, {"id": "gpt-test-tts"}, {"id": "davinci-002"}]})
        if r.url.host == "api.anthropic.com":
            assert r.headers["x-api-key"] == CLAUDE_KEY
            return httpx.Response(200, json={"data": [
                {"id": "claude-a", "display_name": "Claude A",
                 "capabilities": {"structured_outputs": {"supported": True}}},
                {"id": "claude-old", "capabilities": {"structured_outputs": {"supported": False}}}]})
        if r.url.path == "/api/v1/key":
            return httpx.Response(200, json={"data": {}})
        if r.url.host == "openrouter.ai":
            assert "authorization" not in r.headers  # public list: the key is not sent
            return httpx.Response(200, json={"data": [
                {"id": "a/paid-first-by-name", "supported_parameters": ["response_format"],
                 "pricing": {"prompt": "0.0000008", "completion": "0.0000016"}},
                {"id": "v/free:free", "name": "Free", "supported_parameters": ["response_format"],
                 "pricing": {"prompt": "0", "completion": "0"}},
                {"id": "w/free-schema:free", "supported_parameters": ["structured_outputs"],
                 "pricing": {"prompt": "0", "completion": "0"}},
                {"id": "v/paid", "supported_parameters": ["structured_outputs"],
                 "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
                {"id": "v/nojson", "supported_parameters": ["tools"], "pricing": {}}]})
        if r.url.host == "generativelanguage.googleapis.com":
            assert r.headers["x-goog-api-key"] == "AIza-user-key-0123" and "key" not in r.url.params
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-embedding", "supportedGenerationMethods": ["embedContent"]}]})
        return httpx.Response(404)

    t = httpx.MockTransport(handler)
    assert [m["id"] for m in list_models("openai", OPENAI_KEY, transport=t)] == ["gpt-test", "o9-mini"]
    assert [m["id"] for m in list_models("anthropic", CLAUDE_KEY, transport=t)] == ["claude-a"]
    assert [(m["id"], m["free"]) for m in list_models("openrouter", OPENAI_KEY, transport=t)] == [
        ("w/free-schema:free", True), ("v/free:free", True),  # free first, schema-capable first
        ("v/paid", False), ("a/paid-first-by-name", False)]
    assert [m["id"] for m in list_models("gemini", "AIza-user-key-0123", transport=t)] == [
        "gemini-3.8-flash"]
    with pytest.raises(ByokError) as e:
        list_models("groq", "gsk_bad_key_123", transport=httpx.MockTransport(
            lambda r: httpx.Response(401, json={"error": {"message": "Invalid API Key"}})))
    assert e.value.code == "llm_key_rejected" and e.value.status == 400


GOOGLE_BAD_KEY = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                            "status": "INVALID_ARGUMENT", "details": [
                                {"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                                 "reason": "API_KEY_INVALID", "domain": "googleapis.com"}]}}


def test_google_invalid_key_400_is_a_rejected_key():
    # Measured 2026-12-06: Google answers an invalid key with HTTP 400, not 401.
    with pytest.raises(ByokError) as e:
        list_models("gemini", "AIza-user-key-0123", transport=httpx.MockTransport(
            lambda r: httpx.Response(400, json=GOOGLE_BAD_KEY)))
    assert e.value.code == "llm_key_rejected" and e.value.status == 400
    assert "API key not valid" in str(e.value)
    # other provider errors keep the provider's (scrubbed) reason instead of a bare status
    with pytest.raises(ByokError) as e:
        list_models("gemini", "AIza-user-key-0123", transport=httpx.MockTransport(
            lambda r: httpx.Response(400, json={"error": {
                "code": 400, "status": "FAILED_PRECONDITION",
                "message": "User location is not supported for the API use."}})))
    assert e.value.code == "llm_provider_error" and "location is not supported" in str(e.value)
    with pytest.raises(ByokError) as e:
        list_models("gemini", "AIza-user-key-0123", transport=httpx.MockTransport(
            lambda r: httpx.Response(400, json={"error": {"message": "bad AIzaSyLEAKEDKEY0123456789abcdefghij"}})))
    assert "AIzaSyLEAKED" not in str(e.value)


def test_gemini_generate_maps_invalid_key_400_to_auth_error():
    from app.llm.gemini import GeminiProvider

    p = GeminiProvider("AIza-user-key-0123", "gemini-3.8-flash",
                       transport=httpx.MockTransport(lambda r: httpx.Response(400, json=GOOGLE_BAD_KEY)))
    with pytest.raises(AuthError):
        p.generate(REQ)


# -- API -------------------------------------------------------------------------------------

@pytest.fixture
def byok_api(api, monkeypatch):  # noqa: F811
    """The /ask API with retrieval floor 0 and a mock transport for user-key provider calls.
    The server generator fails the test if it is ever used."""
    import app.ask.service as svc
    from app.api.routes import get_byok_transport
    from app.ask.deps import get_generator

    monkeypatch.setattr(svc, "MIN_DENSE_SCORE", 0.0)
    calls: list[httpx.Request] = []
    lock = threading.Lock()

    def handler(r: httpx.Request) -> httpx.Response:
        with lock:
            calls.append(r)
        if r.url.host == "api.anthropic.com":
            return _claude(ANSWER)
        return _chat(ANSWER)

    def server_generator():
        def fail(_req):
            raise AssertionError("the server's own LLM keys must not be used")
        return fail

    api.app.dependency_overrides[get_byok_transport] = lambda: httpx.MockTransport(handler)
    api.app.dependency_overrides[get_generator] = server_generator
    api.calls = calls  # type: ignore[attr-defined]
    yield api
    get_settings.cache_clear()


def _ask(api, cred: dict | None, question: str = "collision at Turn 7"):  # noqa: F811
    body: dict = {"question": question, "filters": {"include_synthetic": True}}
    if cred:
        body["llm"] = cred
    return api.post("/api/v1/ask", json=body)


def test_ask_with_a_user_key_never_leaks_it(byok_api, loaded, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    cred = {"provider": "anthropic", "model": "claude-opus-5-5", "api_key": CLAUDE_KEY}
    r = _ask(byok_api, cred)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "answer" and body["model"]["provider"] == "anthropic"
    assert [c.url.host for c in byok_api.calls] == ["api.anthropic.com"]
    assert byok_api.calls[0].headers["x-api-key"] == CLAUDE_KEY
    assert CLAUDE_KEY not in r.text and CLAUDE_KEY not in caplog.text
    rows = loaded.scalars(select(LLMCall)).all()
    assert [x.provider for x in rows] == ["user:anthropic"]
    dump = json.dumps([{c.name: str(getattr(x, c.name)) for c in x.__table__.columns}
                       for x in [*rows, *loaded.scalars(select(AskTrace)).all()]])
    assert CLAUDE_KEY not in dump


def test_keys_are_isolated_between_concurrent_requests(byok_api, loaded):  # noqa: F811
    from sqlalchemy.orm import sessionmaker

    from app.db.session import get_db

    sessions = sessionmaker(bind=loaded.get_bind(), expire_on_commit=False)

    def own_session():  # one session per request, as in production
        with sessions() as s:
            yield s

    byok_api.app.dependency_overrides[get_db] = own_session
    keys = [f"sk-user-{i:02d}-0123456789abcdef" for i in range(8)]

    def one(key: str) -> int:
        return _ask(byok_api, {"provider": "openai", "model": "gpt-test", "api_key": key}).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(one, keys * 2)) == [200] * 16
    used = sorted(c.headers["authorization"].removeprefix("Bearer ") for c in byok_api.calls)
    assert used == sorted(keys * 2)  # each request's call carried its own key, exactly once


def test_required_mode_never_uses_server_keys(byok_api, monkeypatch):
    import app.ask.deps as deps

    monkeypatch.setenv("LLM_BYOK", "required")
    get_settings.cache_clear()
    monkeypatch.setattr(deps, "get_llm", lambda: (_ for _ in ()).throw(AssertionError("built")))
    byok_api.app.dependency_overrides.pop(deps.get_generator)
    r = _ask(byok_api, None)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "evidence_only" and body["citations"]
    assert any("No language model is connected" in w for w in body["warnings"])
    assert byok_api.calls == []


def test_failed_user_provider_falls_back_to_sources_not_server_keys(byok_api):
    from app.api.routes import get_byok_transport

    byok_api.app.dependency_overrides[get_byok_transport] = lambda: httpx.MockTransport(
        lambda r: httpx.Response(401, json={"error": {"message": f"bad {OPENAI_KEY}"}}))
    r = _ask(byok_api, {"provider": "openai", "model": "gpt-test", "api_key": OPENAI_KEY})
    body = r.json()
    assert r.status_code == 200 and body["mode"] == "evidence_only"
    assert any("rejected the API key" in w for w in body["warnings"])
    assert OPENAI_KEY not in r.text


def test_byok_off_and_bad_input(byok_api, monkeypatch):
    bad = _ask(byok_api, {"provider": "gemini", "model": "../evil", "api_key": "AIza-0123456789"})
    assert bad.status_code == 422 and bad.json()["code"] == "llm_model_invalid"
    short = _ask(byok_api, {"provider": "openai", "model": "m", "api_key": "sk-1"})
    assert short.status_code == 422 and "sk-1" not in short.text
    unknown = _ask(byok_api, {"provider": "acme", "model": "m", "api_key": "k" * 20})
    assert unknown.status_code == 422
    monkeypatch.setenv("LLM_BYOK", "off")
    get_settings.cache_clear()
    off = _ask(byok_api, {"provider": "openai", "model": "m", "api_key": OPENAI_KEY})
    assert off.status_code == 422 and off.json()["code"] == "byok_disabled"


def test_models_endpoint(byok_api):
    from app.api.routes import get_byok_transport

    byok_api.app.dependency_overrides[get_byok_transport] = lambda: httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": [{"id": "gpt-test"}, {"id": "dall-e-3"}]}))
    r = byok_api.post("/api/v1/llm/models", json={"provider": "openai", "api_key": OPENAI_KEY})
    assert r.status_code == 200, r.text
    assert [m["id"] for m in r.json()["models"]] == ["gpt-test"]
    assert r.json()["provider"]["host"] == "api.openai.com" and OPENAI_KEY not in r.text
    byok_api.app.dependency_overrides[get_byok_transport] = lambda: httpx.MockTransport(
        lambda r: httpx.Response(401, json={}))
    r = byok_api.post("/api/v1/llm/models", json={"provider": "openai", "api_key": OPENAI_KEY})
    assert r.status_code == 400 and r.json()["code"] == "llm_key_rejected"
    p = byok_api.get("/api/v1/llm/providers").json()
    assert [x["id"] for x in p["providers"]] == list(PROVIDERS) and "charges" in p["notice"]
