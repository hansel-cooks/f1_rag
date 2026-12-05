"""Polite client behaviour, using an in-memory transport (no network)."""

from pathlib import Path

import httpx
import pytest

from app.ingestion.http import (
    AccessDeniedError,
    FetchError,
    PoliteClient,
    UnsafeUrlError,
    check_url,
    looks_like_challenge,
)

ROBOTS = "User-agent: *\nCrawl-delay: 10\nDisallow: /admin/\n"


def make_client(tmp_path: Path, handler, sleeps: list[float]) -> PoliteClient:
    return PoliteClient(tmp_path, "test-agent", min_interval=1.0, max_retries=3,
                        transport=httpx.MockTransport(handler), sleep=sleeps.append)


def ok_handler(calls: list[str]):
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        return httpx.Response(200, content=b"%PDF-1.4 test", headers={
            "content-type": "application/pdf"})
    return handler


@pytest.mark.parametrize("url", [
    "http://www.fia.com/x.pdf", "https://evil.example.com/x.pdf",
    "https://user:pw@www.fia.com/x", "file:///etc/passwd", "javascript:alert(1)",
])
def test_unsafe_urls_rejected(url):
    with pytest.raises(UnsafeUrlError):
        check_url(url)


def test_crawl_delay_respected_and_cache_used(tmp_path):
    calls: list[str] = []
    sleeps: list[float] = []
    c = make_client(tmp_path, ok_handler(calls), sleeps)
    assert c.interval_for("www.fia.com") == 10.0  # robots Crawl-delay beats 1 s default
    c.get("https://www.fia.com/a.pdf")
    c.get("https://www.fia.com/b.pdf")
    assert any(s > 9 for s in sleeps), sleeps
    before = len(calls)
    r = c.get("https://www.fia.com/a.pdf")
    assert r.from_cache and len(calls) == before


def test_robots_disallow(tmp_path):
    c = make_client(tmp_path, ok_handler([]), [])
    with pytest.raises(AccessDeniedError):
        c.get("https://www.fia.com/admin/secret")


def test_403_stops_host(tmp_path):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        return httpx.Response(403)
    c = make_client(tmp_path, handler, [])
    with pytest.raises(AccessDeniedError):
        c.get("https://www.fia.com/a.pdf")
    with pytest.raises(AccessDeniedError, match="previously denied"):
        c.get("https://www.fia.com/b.pdf")


def test_retries_then_gives_up_on_500(tmp_path):
    calls: list[str] = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        return httpx.Response(503)
    c = make_client(tmp_path, handler, [])
    with pytest.raises(FetchError):
        c.get("https://www.fia.com/a.pdf")
    assert calls.count("/a.pdf") == 3


def test_redirect_off_allowlist_rejected(tmp_path):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if req.url.host == "www.fia.com":
            return httpx.Response(302, headers={"location": "https://evil.example.com/x"})
        return httpx.Response(200, text="x")
    c = make_client(tmp_path, handler, [])
    with pytest.raises(UnsafeUrlError):
        c.get("https://www.fia.com/a.pdf")


def test_challenge_detection():
    assert looks_like_challenge("<html><head><title>Just a moment...</title>")
    assert looks_like_challenge('<script src="/cdn-cgi/challenge-platform/x.js">')
    # Regression: normal fia.com pages reference a Drupal module named boost_captcha.
    assert not looks_like_challenge('{"boost_captcha":{"recaptcha_public_key":""}}')
