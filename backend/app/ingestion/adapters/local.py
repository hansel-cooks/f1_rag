"""Local-file adapter: ingests PDFs from a directory.

Each PDF may have a sidecar `<name>.json` holding ManifestEntry fields (source_url, season,
event_name, title, is_synthetic, ...). Without a sidecar the source_url is a file:// URI,
which marks the record as having no verified public origin.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.ingestion.adapters.base import FetchedDocument
from app.ingestion.classify import classify_category, classify_doc_type, document_number
from app.ingestion.manifest import ManifestEntry


class LocalAdapter:
    name = "local"

    def __init__(self, root: Path) -> None:
        self.root = root

    def discover(self, season: int | None = None) -> list[ManifestEntry]:
        entries: list[ManifestEntry] = []
        for pdf in sorted(self.root.glob("*.pdf")):
            meta: dict[str, object] = {}
            sidecar = pdf.with_suffix(".json")
            if sidecar.exists():
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
            title = str(meta.get("title") or pdf.stem)
            doc_type = str(meta.get("doc_type") or classify_doc_type(title))
            entry = ManifestEntry.model_validate({
                "source_url": pdf.resolve().as_uri(),
                "title": title,
                "doc_type": doc_type,
                "document_no": document_number(title),
                "category_hint": classify_category(title) if doc_type == "decision" else None,
                **meta,
                "adapter": "local",
                "local_path": str(pdf.resolve()),
            })
            if season is not None and entry.season not in (None, season):
                continue
            entries.append(entry)
        return entries

    def fetch(self, entry: ManifestEntry) -> FetchedDocument:
        assert entry.local_path, "local entries always carry local_path"
        content = Path(entry.local_path).read_bytes()
        if not content.startswith(b"%PDF"):
            raise ValueError("not a PDF")
        return FetchedDocument(entry=entry, content=content)
