"""Public-API protections: rate limits, size cap, concurrency bound, headers, CORS, errors."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.api.protect import ProtectMiddleware, SlidingWindow, client_ip
from app.core.config import Settings


def _app(**kw: object) -> TestClient:
    base: dict[str, object] = {"rate_ask_per_minute": 3, "rate_ask_per_hour": 100,
                               "rate_ask_global_per_minute": 100, "rate_models_per_minute": 2,
                               "rate_default_per_minute": 5, "ask_concurrency": 1,
                               "max_body_bytes": 100}
    base.update(kw)
    app = FastAPI()

    @app.post("/api/v1/ask")
    async def ask(request: Request) -> dict[str, int]:
        return {"n": len(await request.body())}

    @app.get("/api/v1/health")
    def health() -> dict[str, str]:
        return {"ok": "yes"}

    app.add_middleware(ProtectMiddleware, settings=Settings(**base))  # type: ignore[arg-type]
    return TestClient(app)


def test_ask_rate_limit_per_ip_with_retry_after():
    c = _app()
    assert [c.post("/api/v1/ask", content=b"{}").status_code for _ in range(3)] == [200] * 3
    r = c.post("/api/v1/ask", content=b"{}")
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
    assert 1 <= int(r.headers["retry-after"]) <= 60
    assert c.get("/api/v1/health").status_code == 200  # other buckets unaffected


def test_global_ask_limit_ignores_spoofed_ips():
    c = _app(rate_ask_global_per_minute=2, trusted_proxy_hops=1)
    codes = [c.post("/api/v1/ask", content=b"{}", headers={"x-forwarded-for": f"10.0.0.{i}"})
             .status_code for i in range(3)]
    assert codes == [200, 200, 429]


def test_body_size_cap():
    c = _app()
    r = c.post("/api/v1/ask", content=b"x" * 101)
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"

    def chunks():  # no content-length: counted while streaming
        yield b"x" * 60
        yield b"x" * 60

    assert c.post("/api/v1/ask", content=chunks()).status_code == 413


def test_security_headers_and_no_store():
    r = _app().post("/api/v1/ask", content=b"{}")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"].startswith("default-src 'none'")
    assert r.headers["cache-control"] == "no-store"
    assert "strict-transport-security" in r.headers


def test_concurrency_bound():
    mw = ProtectMiddleware(lambda s, r, se: asyncio.sleep(0), Settings(ask_concurrency=1))

    async def run() -> list[int]:
        statuses: list[int] = []

        async def slow_app(scope, receive, send):  # holds the only slot
            await asyncio.sleep(0.2)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        mw.app = slow_app

        async def call() -> None:
            async def receive():
                return {"type": "http.request", "body": b"{}", "more_body": False}

            async def send(m):
                if m["type"] == "http.response.start":
                    statuses.append(m["status"])

            await mw({"type": "http", "method": "POST", "path": "/api/v1/ask", "headers": [],
                      "client": ("1.2.3.4", 1)}, receive, send)

        await asyncio.gather(call(), call())
        return sorted(statuses)

    assert asyncio.run(run()) == [200, 503]


def test_client_ip_and_window():
    scope = {"headers": [(b"x-forwarded-for", b"6.6.6.6, 1.2.3.4")], "client": ("10.0.0.1", 5)}
    assert client_ip(scope, 0) == "10.0.0.1"  # proxies not trusted: socket peer
    assert client_ip(scope, 1) == "1.2.3.4"  # the entry our proxy appended, not the spoofable one
    cf = {"headers": [(b"x-forwarded-for", b"203.0.113.9"), (b"cf-connecting-ip", b"198.51.100.4")],
          "client": ("10.0.0.1", 5)}
    assert client_ip(cf, 1, "cf-connecting-ip") == "198.51.100.4"  # edge header wins over XFF
    assert client_ip(cf, 1, "CF-Connecting-IP") == "198.51.100.4"
    bad = {"headers": [(b"x-forwarded-for", b"1.2.3.4"), (b"cf-connecting-ip", b"not-an-ip")],
           "client": ("10.0.0.1", 5)}
    assert client_ip(bad, 1, "cf-connecting-ip") == "1.2.3.4"  # junk value: fall back
    assert client_ip(bad, 0, "cf-connecting-ip") == "10.0.0.1"
    assert client_ip({"headers": [(b"cf-connecting-ip", b"2001:db8::1")]}, 0,
                     "cf-connecting-ip") == "2001:db8::1"
    w = SlidingWindow(2, 10)
    assert w.hit("a", 0) is None and w.hit("a", 1) is None and w.hit("a", 2) == 8
    assert w.hit("a", 10.5) is None  # the first event expired


def test_wildcard_origin_refused():
    with pytest.raises(ValueError):
        Settings(allowed_origins="*")


def test_real_app_cors_and_unexpected_errors(monkeypatch):
    from app.api.main import create_app
    from app.core.config import get_settings

    monkeypatch.setenv("ALLOWED_ORIGINS", "https://racecontrol.example")
    get_settings.cache_clear()
    app = create_app()

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret detail sk-should-not-leak")

    c = TestClient(app, raise_server_exceptions=False)
    ok = c.options("/api/v1/ask", headers={"origin": "https://racecontrol.example",
                                           "access-control-request-method": "POST"})
    assert ok.headers["access-control-allow-origin"] == "https://racecontrol.example"
    bad = c.options("/api/v1/ask", headers={"origin": "https://evil.example",
                                            "access-control-request-method": "POST"})
    assert "access-control-allow-origin" not in bad.headers
    r = c.get("/boom")
    assert r.status_code == 500 and r.json()["code"] == "internal_error"
    assert "secret" not in r.text and "sk-" not in r.text
