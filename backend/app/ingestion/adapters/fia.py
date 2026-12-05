"""FIA adapter: discovers Formula One event documents from fia.com HTML.

Navigation follows the links the site actually publishes:
championship page -> season <option> -> event <option>s -> document rows.
No URL patterns are guessed; the only fixed URL is the championship entry point.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urljoin

from bs4 import BeautifulSoup

from app.core.logging import log
from app.ingestion.adapters.base import FetchedDocument
from app.ingestion.classify import classify_category, classify_doc_type, document_number
from app.ingestion.http import PoliteClient
from app.ingestion.manifest import ManifestEntry

logger = logging.getLogger(__name__)

BASE = "https://www.fia.com"
F1_CHAMPIONSHIP_URL = f"{BASE}/documents/championships/fia-formula-one-world-championship-14"
# fia.com labels publication times "CET". We store them with that fixed offset as printed
# and keep the raw string; we do not guess whether summer times were really CEST.
FIA_LABELLED_CET = timezone(timedelta(hours=1), "CET")
_PUBLISHED = re.compile(r"(\d{2})\.(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})")


def parse_published(text: str) -> datetime | None:
    m = _PUBLISHED.search(text or "")
    if not m:
        return None
    d, mo, y, h, mi = (int(x) for x in m.groups())
    return datetime(2000 + y, mo, d, h, mi, tzinfo=FIA_LABELLED_CET)


def find_season_url(html: str, season: int, page_url: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    for opt in soup.find_all("option"):
        if opt.get_text(strip=True).upper() == f"SEASON {season}":
            return urljoin(page_url, str(opt.get("value")))
    return None


def find_event_urls(html: str, page_url: str) -> list[tuple[str, str]]:
    """(event name, absolute url) for each event <option> on a season page."""
    soup = BeautifulSoup(html, "html.parser")
    out: list[tuple[str, str]] = []
    for opt in soup.find_all("option"):
        value = str(opt.get("value") or "")
        if "/event/" in value:
            out.append((opt.get_text(strip=True), urljoin(page_url, value)))
    return out


def parse_event_page(html: str, page_url: str, season: int, event_name: str) -> list[ManifestEntry]:
    soup = BeautifulSoup(html, "html.parser")
    entries: list[ManifestEntry] = []
    for row in soup.select("li.document-row"):
        a = row.find("a", href=True)
        if a is None or not str(a["href"]).lower().endswith(".pdf"):
            continue
        title_el = row.select_one(".title")
        title = title_el.get_text(" ", strip=True) if title_el else unquote(str(a["href"]).split("/")[-1])
        pub_el = row.select_one(".published .date-display-single")
        pub_raw = pub_el.get_text(strip=True) if pub_el else ""
        doc_type = classify_doc_type(title)
        entries.append(ManifestEntry(
            source_url=urljoin(page_url, str(a["href"])),
            source_page=page_url,
            title=title,
            adapter="fia",
            season=season,
            event_name=event_name,
            document_no=document_number(title),
            published_at=parse_published(pub_raw),
            doc_type=doc_type,
            category_hint=classify_category(title) if doc_type in ("decision", "summons") else None,
            extra={"published_raw": pub_raw} if pub_raw else {},
        ))
    return entries


class FiaAdapter:
    name = "fia"

    def __init__(self, client: PoliteClient, entry_url: str = F1_CHAMPIONSHIP_URL) -> None:
        self.client = client
        self.entry_url = entry_url

    def discover(self, season: int, events: list[str] | None = None) -> list[ManifestEntry]:
        root = self.client.get(self.entry_url)
        html = root.content.decode("utf-8", "replace")
        season_url = find_season_url(html, season, root.final_url)
        if season_url is None:
            raise LookupError(f"season {season} not listed at {self.entry_url}")
        if season_url.rstrip("/") != root.final_url.rstrip("/"):
            page = self.client.get(season_url)
            html, season_url = page.content.decode("utf-8", "replace"), page.final_url

        found: list[ManifestEntry] = []
        for event_name, url in find_event_urls(html, season_url):
            if events and event_name not in events:
                continue
            page = self.client.get(url)
            rows = parse_event_page(page.content.decode("utf-8", "replace"), page.final_url,
                                    season, event_name)
            log(logger, logging.INFO, "event discovered", event=event_name, documents=len(rows))
            found.extend(rows)
        return found

    def fetch(self, entry: ManifestEntry) -> FetchedDocument:
        res = self.client.get(entry.source_url)
        if not res.content.startswith(b"%PDF"):
            raise ValueError(f"not a PDF (content-type {res.content_type!r})")
        return FetchedDocument(entry=entry, content=res.content)
