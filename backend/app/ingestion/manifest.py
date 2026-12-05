"""Source manifest: one JSON line per discovered document.

The manifest is the acquisition ledger. It records failures and skipped documents as
well as successes, so coverage reports never pretend a missing source was searched.
A hand-curated manifest in the same format can replace discovery if the site changes.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

EntryStatus = Literal[
    "discovered",  # link found, not fetched yet
    "fetched",  # bytes stored locally
    "fetch_failed",
    "access_denied",
    "skipped",  # out of scope for this run (e.g. classification sheets)
]


class ManifestEntry(BaseModel):
    source_url: str
    source_page: str | None = None
    title: str | None = None
    adapter: Literal["fia", "local"]
    season: int | None = None
    event_name: str | None = None
    document_no: int | None = None
    published_at: datetime | None = None
    doc_type: str = "unknown"
    category_hint: str | None = None
    status: EntryStatus = "discovered"
    sha256: str | None = None
    local_path: str | None = None
    fetched_at: datetime | None = None
    error: str | None = None
    is_synthetic: bool = False
    extra: dict[str, str] = Field(default_factory=dict)


def read_manifest(path: Path) -> list[ManifestEntry]:
    if not path.exists():
        return []
    return [
        ManifestEntry.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def write_manifest(path: Path, entries: list[ManifestEntry]) -> None:
    """Write entries, de-duplicated by source_url (last one wins), in a stable order."""
    by_url: dict[str, ManifestEntry] = {}
    for e in entries:
        by_url[e.source_url] = e
    ordered = sorted(by_url.values(), key=lambda e: (e.event_name or "", e.document_no or 0,
                                                     e.source_url))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(e.model_dump_json() + "\n" for e in ordered), encoding="utf-8")
    tmp.replace(path)


def merge(existing: list[ManifestEntry], discovered: list[ManifestEntry]) -> list[ManifestEntry]:
    """Add newly discovered entries; keep fetch state of known ones but refresh listing metadata."""
    by_url = {e.source_url: e for e in existing}
    for d in discovered:
        old = by_url.get(d.source_url)
        if old is None:
            by_url[d.source_url] = d
        else:
            by_url[d.source_url] = old.model_copy(update={
                "title": d.title, "published_at": d.published_at, "document_no": d.document_no,
                "doc_type": d.doc_type, "category_hint": d.category_hint,
                "source_page": d.source_page, "event_name": d.event_name,
            })
    return list(by_url.values())
