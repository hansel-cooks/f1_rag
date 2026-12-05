"""Polite HTTP client for public sources.

- Only https URLs on an explicit host allowlist (unsafe-URL guard).
- Honours robots.txt Disallow rules and Crawl-delay (fia.com sets 10 s, which overrides
  the 1 req/s default from the spec).
- Bounded retries with backoff on timeouts and 5xx. Stops on 401/403/429 and on pages
  that look like bot challenges; it never tries to get around them.
- Caches GET bodies on disk, keyed by URL hash, so re-runs do not re-download.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
import urllib.robotparser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.core.logging import log

logger = logging.getLogger(__name__)

ALLOWED_HOSTS = frozenset({"www.fia.com", "fia.com"})
# Signals of an interstitial bot challenge. Kept specific: normal fia.com pages load a
# Drupal module named "boost_captcha", so a bare "captcha" substring is not a signal.
_CHALLENGE_TITLES = re.compile(
    r"<title>\s*(just a moment|attention required|access denied|verify you are human)", re.I)
_CHALLENGE_SCRIPTS = re.compile(r"cdn-cgi/challenge-platform|cf-chl-|g-recaptcha\"|h-captcha\"",
                                re.I)


def looks_like_challenge(html: str) -> bool:
    head = html[:20000]
    return bool(_CHALLENGE_TITLES.search(head) or _CHALLENGE_SCRIPTS.search(head))


class UnsafeUrlError(ValueError):
    pass


class AccessDeniedError(RuntimeError):
    """The source refused access. The pipeline must stop for this host."""


class FetchError(RuntimeError):
    pass


def check_url(url: str, allowed_hosts: frozenset[str] = ALLOWED_HOSTS) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise UnsafeUrlError(f"only https is allowed: {url!r}")
    if parsed.hostname not in allowed_hosts:
        raise UnsafeUrlError(f"host not on allowlist: {parsed.hostname!r}")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("credentials in URL are not allowed")
    return url


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int
    content: bytes
    content_type: str
    from_cache: bool


class PoliteClient:
    def __init__(
        self,
        cache_dir: Path,
        user_agent: str,
        min_interval: float = 1.0,
        timeout: float = 30.0,
        max_retries: int = 3,
        allowed_hosts: frozenset[str] = ALLOWED_HOSTS,
        transport: httpx.BaseTransport | None = None,
        sleep=time.sleep,
    ) -> None:
        self.cache_dir = cache_dir
        self.user_agent = user_agent
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.allowed_hosts = allowed_hosts
        self._sleep = sleep
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._denied_hosts: set[str] = set()
        self._client = httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- robots ---------------------------------------------------------------
    def _robots_for(self, host: str) -> urllib.robotparser.RobotFileParser:
        if host not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            robots_url = f"https://{host}/robots.txt"
            try:
                self._throttle(host, self.min_interval)
                resp = self._client.get(robots_url)
                rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
            except httpx.HTTPError:
                rp.parse([])  # unreachable robots.txt: no rules, keep default interval
            self._robots[host] = rp
        return self._robots[host]

    def interval_for(self, host: str) -> float:
        delay = self._robots_for(host).crawl_delay(self.user_agent)
        return max(self.min_interval, float(delay or 0))

    def _throttle(self, host: str, interval: float) -> None:
        last = self._last_request.get(host)
        if last is not None:
            wait = interval - (time.monotonic() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = time.monotonic()

    # -- cache ----------------------------------------------------------------
    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / "http" / hashlib.sha256(url.encode()).hexdigest()

    # -- fetch ----------------------------------------------------------------
    def get(self, url: str, use_cache: bool = True) -> FetchResult:
        check_url(url, self.allowed_hosts)
        host = urlparse(url).hostname or ""
        if host in self._denied_hosts:
            raise AccessDeniedError(f"{host} previously denied access; not retrying")

        cache = self._cache_path(url)
        if use_cache and cache.exists():
            meta = cache.with_suffix(".meta").read_text(encoding="utf-8").split("\n", 1)
            return FetchResult(url, meta[0], 200, cache.read_bytes(),
                               meta[1] if len(meta) > 1 else "", True)

        robots = self._robots_for(host)
        if not robots.can_fetch(self.user_agent, url):
            raise AccessDeniedError(f"robots.txt disallows {url}")
        interval = self.interval_for(host)

        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle(host, interval)
            try:
                resp = self._client.get(url)
            except httpx.TimeoutException as e:
                last_error = e
                log(logger, logging.WARNING, "timeout", url=url, attempt=attempt)
                self._sleep(min(2**attempt, 30))
                continue
            except httpx.HTTPError as e:
                last_error = e
                log(logger, logging.WARNING, "http error", url=url, attempt=attempt, error=str(e))
                self._sleep(min(2**attempt, 30))
                continue

            check_url(str(resp.url), self.allowed_hosts)  # redirects must stay on allowlist
            if resp.status_code in (401, 403, 429):
                self._denied_hosts.add(host)
                raise AccessDeniedError(f"{resp.status_code} from {url}; stopping for {host}")
            if resp.status_code >= 500:
                last_error = FetchError(f"{resp.status_code} from {url}")
                self._sleep(min(2**attempt, 30))
                continue
            if resp.status_code >= 400:
                raise FetchError(f"{resp.status_code} from {url}")

            ctype = resp.headers.get("content-type", "")
            if "html" in ctype and looks_like_challenge(resp.text):
                self._denied_hosts.add(host)
                raise AccessDeniedError(f"bot challenge at {url}; stopping for {host}")

            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(resp.content)
            cache.with_suffix(".meta").write_text(f"{resp.url}\n{ctype}", encoding="utf-8")
            return FetchResult(url, str(resp.url), resp.status_code, resp.content, ctype, False)

        raise FetchError(f"giving up on {url} after {self.max_retries} attempts: {last_error}")
