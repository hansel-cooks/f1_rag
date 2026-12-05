# Architecture (as built through Sprint 1)

```
                 OFFLINE (ingestion CLI)                                 ONLINE (FastAPI)
fia.com HTML ─► FiaAdapter.discover ─► manifest.jsonl                GET /api/v1/health
local PDFs  ─► LocalAdapter.discover ─┘      │                       GET /api/v1/incidents
                                             ▼                       GET /api/v1/incidents/{id}
                     fetch (PoliteClient) ─► sha256 ─► data/raw/     GET /api/v1/coverage
                                             │                              ▲
                     pdfplumber pages ─► parse_decision (spans)             │
                                             │                              │
                     validate_decision ─► quarantine/*.json (errors)        │
                                             │                              │
                     persist (idempotent upsert) ─► SQL database ───────────┘
                     documents · events · drivers/teams+aliases · incidents · participants
                     decisions · penalties · incident_article_links · evidence_spans
```

Planned for later sprints and not built yet: regulation article ingestion and chunking,
Qdrant/BM25 indexes, the LLM adapter, /ask, /precedents, /assess, /stats, the frontend.

## Module map

| Path | Responsibility |
|---|---|
| `backend/app/core` | settings (env vars), JSON logging with request IDs and redaction |
| `backend/app/db` | SQLAlchemy models (spec §05), engine/session |
| `backend/alembic` | migrations, portable across PostgreSQL and SQLite |
| `backend/app/ingestion/http.py` | polite HTTP client: allowlist, robots, crawl delay, retries, cache |
| `backend/app/ingestion/adapters` | `SourceAdapter` protocol, FIA and local-file adapters |
| `backend/app/ingestion/manifest.py` | JSONL acquisition ledger (successes and failures) |
| `backend/app/ingestion/classify.py` | title → document type; text → incident category |
| `backend/app/ingestion/parser.py` | deterministic decision parser with per-field evidence spans |
| `backend/app/ingestion/validate.py` | Pydantic validation, cross-checks against the listing, quarantine |
| `backend/app/ingestion/persist.py` | idempotent upserts, supersession, alias tables |
| `backend/app/ingestion/pipeline.py` | per-document workflow, run stats, ingest_runs |
| `backend/app/ingestion/cli.py` | `discover`, `ingest`, `ingest-local`, `review`, `report` |
| `backend/app/api` | FastAPI app, error envelope, read-only routes |

## Key decisions

1. **Deterministic parsing first.** FIA decisions use a fixed labelled layout, so header and
   decision fields come from rules, not an LLM. Each field records its page and character
   offsets, so any value can be checked against the PDF. Schema-constrained LLM extraction
   is reserved for fine-grained facts (overlap, corner phase, ...) in a later sprint.
2. **Identity = (source_url, sha256).** Same bytes are never re-parsed unless the parser
   version changes. New bytes at a known URL create a new document that supersedes the old
   one; the old decisions stay for audit with `status='superseded'`.
3. **Summons are not decisions.** They are classified separately and never produce
   incidents, so allegations cannot be counted as outcomes.
4. **Other parties are resolved conservatively.** A car number mentioned in a Fact maps to a
   driver only if that number belongs to exactly one driver in the same season, and the
   participant records `driver_source='car_number_same_season'`.
5. **Portable SQL.** PostgreSQL is the runtime database (compose); tests use temporary
   SQLite databases created by the real migrations. Only portable column types are used,
   and both engines were checked on 2026-12-05.
6. **Synthetic fixtures are generated, labelled and excluded.** Season 2099, invented names,
   a "SYNTHETIC FIXTURE - NOT AN FIA DOCUMENT" footer, `is_synthetic=true`, and the API
   filters them out unless `include_synthetic=true`.
