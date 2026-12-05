"""Typed interface shared by source adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.ingestion.manifest import ManifestEntry


@dataclass
class FetchedDocument:
    entry: ManifestEntry
    content: bytes


class SourceAdapter(Protocol):
    name: str

    def discover(self, season: int) -> list[ManifestEntry]:
        """Return manifest entries for documents found at the source. No downloads."""
        ...

    def fetch(self, entry: ManifestEntry) -> FetchedDocument:
        """Return the document bytes for one entry. Raises on failure."""
        ...
