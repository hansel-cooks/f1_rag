# Source registry

Every source the pipeline reads, how it is reached, and what we may do with it.
Public availability does not by itself give redistribution rights: raw PDFs stay in
`data/raw/` (git-ignored) and are never committed or bundled.

| Source | Entry point | Status | Access rules applied |
|---|---|---|---|
| FIA event documents, F1 | https://www.fia.com/documents/championships/fia-formula-one-world-championship-14 | **In use (Sprint 1)**, 2025 season | robots.txt honoured; `Crawl-delay: 10` (stricter than our 1 req/s default) is applied; HTTPS + host allowlist; stop on 401/403/429 or bot challenge; disk cache |
| F1 Sporting Regulations | https://www.fia.com/regulation/category/110 | **In use (Sprint 2)**: 2025 Issues 1-5 | same client |
| International Sporting Code + appendices | https://www.fia.com/regulation/category/123 | **In use (Sprint 2)**: Appendix L 2025 edition, Chapter IV only. ISC body not yet | same client |
| FIA driving standards / penalty guidelines | https://www.fia.com/ | Not yet; non-binding status to be recorded | same client |
| Ask the Stewards | https://askthestewards.com/ | Manual cross-checking only; never scraped or used as a data source | n/a |
| F1DB, OpenF1 | github.com/f1db/f1db, openf1.org | Optional, not used | n/a |

## How FIA documents are discovered

1. The championship page lists seasons as `<option>`s. We pick the one whose text is
   `SEASON <year>`.
2. The season page lists events as `<option>`s whose value contains `/event/`.
3. Each event page lists `li.document-row` items, each with a PDF link, a title
   (`Doc N - Type - Car X - Subject`) and a "Published on DD.MM.YY HH:MM CET" timestamp.

No URL is constructed by pattern; every link comes from the HTML. If the markup changes,
a hand-curated manifest (`data/manifests/*.jsonl`, one `ManifestEntry` per line) can be
used instead.

## How regulations are discovered

The regulation pages group links in nested `div.view-grouping-content` blocks, each preceded
by a sibling `div.view-grouping-header` (e.g. "Archives" > "2025" > "Sporting"). Each
`li.list-item` has a PDF link, a `.title` and a "Published on DD.MM.YY" date (no time).
- F1SR: header path contains the season and "Sporting"; title "... Sporting Regulations -
  Issue N ...". Manifest: `data/manifests/fia_regulations_<season>.jsonl`.
- Appendix L: under the "Appendix L" header, title "Appendix L - International Drivers'
  licences, ... conduct - <year>". One edition per year is listed.

Effective dates are not published on the listing. Every issue is stored with
`effective_date_status='unverified'` and no interval. The 2025 Appendix L listed today was
published on 10.12.25, after almost all 2025 incidents; earlier 2025 versions are not listed.

## Provenance recorded per document

`source_url`, `source_page`, `title`, `document_no`, `published_at` (with the raw string),
`fetched_at`, `sha256`, `parser_version`, `status`, `local_path`, `adapter`, `is_synthetic`.

## Known caveats

- fia.com labels times "CET" all year. We store them with a fixed +01:00 offset as printed
  and keep the raw string; we do not assume summer times were really CEST.
- Event round numbers are not published on the document pages, so `events.round` is NULL.
