"""Abuse protection for the public API: rate limits, body size cap, bounded concurrency,
security headers and owner-only endpoints.

Everything is in memory and per process. The free Render plan runs one instance, so that is
enough; with several instances the limits would apply per instance. Client IPs are used only
as rate-limit keys in memory and are never logged or stored.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Header

from app.api.errors import ApiError
from app.core.config import Settings, get_settings
from app.core.logging import request_id_var

Scope = dict[str, Any]
Message = dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
    (b"cross-origin-resource-policy", b"cross-origin"),
]
API_CSP = (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")
DOC_PATHS = ("/docs", "/redoc", "/openapi.json")


class SlidingWindow:
    """At most `limit` events per `window` seconds per key."""

    def __init__(self, limit: int, window: float, max_keys: int = 50_000) -> None:
        self.limit, self.window, self.max_keys = limit, window, max_keys
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, now: float | None = None) -> float | None:
        """Record an event; returns None if allowed, else seconds until one is allowed."""
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._events.get(key)
            if q is None:
                if len(self._events) >= self.max_keys:  # bound memory under IP churn
                    self._prune(now)
                q = self._events.setdefault(key, deque())
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return max(1.0, q[0] + self.window - now)
            q.append(now)
            return None

    def _prune(self, now: float) -> None:
        for k in [k for k, q in self._events.items() if not q or q[-1] <= now - self.window]:
            del self._events[k]
        if len(self._events) >= self.max_keys:
            self._events.clear()


def _valid_ip(value: str) -> str | None:
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def client_ip(scope: Scope, hops: int, header: str = "") -> str:
    """The rate-limit key for a request.

    ``header`` (CLIENT_IP_HEADER) names a single-IP header set by the edge proxy that clients
    cannot forge; on Render that is Cloudflare's ``cf-connecting-ip`` (Cloudflare answers 403
    to client-supplied copies). Measured on Render (2026-12-06): the last X-Forwarded-For entry
    is client-controlled there, so ``hops`` is only a fallback for other hosts.
    """
    headers = scope.get("headers") or []
    if header:
        wanted = header.lower().encode("latin-1")
        for name, value in headers:
            if name == wanted:
                ip = _valid_ip(value.decode("latin-1"))
                if ip:
                    return ip
    if hops > 0:
        for name, value in headers:
            if name == b"x-forwarded-for":
                parts = [p.strip() for p in value.decode("latin-1").split(",") if p.strip()]
                if len(parts) >= hops:
                    return parts[-hops]
    client = scope.get("client")
    return str(client[0]) if client else "unknown"


async def _json_error(send: Send, status: int, code: str, message: str,
                      retry_after: float | None = None) -> None:
    body = json.dumps({"code": code, "message": message,
                       "trace_id": request_id_var.get()}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if retry_after is not None:
        headers.append((b"retry-after", str(int(retry_after + 0.999)).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class ProtectMiddleware:
    """Pure ASGI: runs before routing, so rejected requests cost almost nothing."""

    def __init__(self, app: ASGIApp, settings: Settings | None = None) -> None:
        self.app = app
        s = settings or get_settings()
        self.s = s
        self.limits: dict[str, list[tuple[SlidingWindow, bool]]] = {
            # (window, keyed per IP?)
            "ask": [(SlidingWindow(s.rate_ask_per_minute, 60), True),
                    (SlidingWindow(s.rate_ask_per_hour, 3600), True),
                    (SlidingWindow(s.rate_ask_global_per_minute, 60), False)],
            "models": [(SlidingWindow(s.rate_models_per_minute, 60), True)],
            "default": [(SlidingWindow(s.rate_default_per_minute, 60), True)],
        }
        self.ask_slots = asyncio.Semaphore(max(1, s.ask_concurrency))

    def _bucket(self, method: str, path: str) -> str:
        if method == "POST" and path == "/api/v1/ask":
            return "ask"
        if method == "POST" and path == "/api/v1/llm/models":
            return "models"
        return "default"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method, path = scope["method"], scope["path"]

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or []) + SECURITY_HEADERS
                if not path.startswith(DOC_PATHS):
                    headers.append(API_CSP)
                if path.startswith(("/api/v1/ask", "/api/v1/llm")):
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        if method == "OPTIONS":  # CORS preflight: no body, not rate limited
            await self.app(scope, receive, send_with_headers)
            return

        # Body size: refuse early on a declared length, and count streamed bytes otherwise.
        limit = self.s.max_body_bytes
        for name, value in scope.get("headers") or []:
            if name == b"content-length" and value.isdigit() and int(value) > limit:
                await _json_error(send_with_headers, 413, "payload_too_large",
                                  f"Request body is larger than {limit} bytes.")
                return
        ip = client_ip(scope, self.s.trusted_proxy_hops, self.s.client_ip_header)
        bucket = self._bucket(method, path)
        for window, per_ip in self.limits[bucket]:
            wait = window.hit(f"{bucket}:{ip}" if per_ip else bucket)
            if wait is not None:
                await _json_error(send_with_headers, 429, "rate_limited",
                                  "Too many requests; please wait and try again.", wait)
                return

        # Without a (trusted) length, read the body here, up to the cap, and replay it.
        body, more = b"", method in ("POST", "PUT", "PATCH")
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return  # client went away
            body += message.get("body", b"")
            if len(body) > limit:
                await _json_error(send_with_headers, 413, "payload_too_large",
                                  f"Request body is larger than {limit} bytes.")
                return
            more = message.get("more_body", False)
        replayed = False

        async def limited_receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        if bucket != "ask":
            await self.app(scope, limited_receive, send_with_headers)
            return
        if self.ask_slots.locked():
            await _json_error(send_with_headers, 503, "busy",
                              "The server is answering other questions; try again shortly.", 10)
            return
        async with self.ask_slots:
            await self.app(scope, limited_receive, send_with_headers)


def require_admin(x_admin_token: str = Header(default="")) -> None:
    """Owner-only endpoints. Without ADMIN_TOKEN configured they do not exist (404)."""
    expected = get_settings().admin_token.get_secret_value()
    if not expected:
        raise ApiError(404, "not_found", "Not Found")
    if not hmac.compare_digest(x_admin_token.encode(), expected.encode()):
        raise ApiError(403, "forbidden", "Admin token required.")
