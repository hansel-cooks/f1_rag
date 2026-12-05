# Architecture (as built through Sprint 1 and part of Sprint 2)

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

Sprint 2 so far adds the LLM layer (`app/llm`, ledger `llm_calls`) and regulations:
fia.com regulation pages -> `regulations discover` -> `fia_regulations_<season>.jsonl` ->
fetch -> `regparser` (layout-specific page text, articles with spans) -> `regulation_issues`,
`articles`, `evidence_spans(record_type='article')` -> `resolve_article_links`.

Retrieval (`app/retrieval`): `chunking` (articles, decision fact/outcome/reason, from spans)
-> `indexer` (sync `chunks`, embed changed text, Qdrant upsert) -> `search.DenseRetriever`
(exact-article priority, filters, as-of cutoff, issue merge). CLI `app.retrieval.cli`.

Answering (`app/ask`): `router.analyse` (season, event, driver, article refs, from DB names)
-> `gather_evidence` (articles + decisions, relevance floor) -> LLM JSON claims ->
`validate_answer` -> retry once -> `evidence_only` fallback -> `POST /api/v1/ask`, traced in
`ask_traces`.

Not built yet: BM25 + reranking, /precedents, /assess, /stats, frontend.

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
| `backend/app/ingestion/regparser.py` | regulation article parser (F1SR, Appendix L ch. IV English column) |
| `backend/app/ingestion/regulations.py` | regulation discovery, persistence, issue selection, link resolution |
| `backend/app/llm` | provider-independent LLM interface, Gemini/Groq/fake, caps and usage ledger |
| `backend/app/ingestion/cli.py` | `discover`, `ingest`, `ingest-local`, `review`, `report`, `verify`, `regulations`, `llm` |
| `backend/app/retrieval` | chunking, embedders (BGE-M3, fake), Qdrant/in-memory stores, indexer, dense search |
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
7. **Regulation issues are selected, not assumed.** fia.com publishes dates of publication,
   not of effect. Issues are stored `effective_date_status='unverified'` with no interval.
   A citation is linked to the latest issue published on or before the decision date
   (`candidate`), or to the earliest one published after it (`candidate_later`) when that is
   all that exists, and the status says which. Only a verified half-open interval
   [from, to) gives `resolved`. Other statuses: `not_found` (article absent in that issue),
   `not_ingested` (family not ingested, e.g. the ISC body), `unparsed`.
8. **Bilingual Appendix L is read column-wise.** The PDF sets French and English side by
   side; pdfplumber crops the right half so article text is English only. Only Chapter IV
   (code of driving conduct on circuits) is parsed; the end-of-document amendment section
   repeats chapter headings and is never re-entered.
9. **Vectors hold no text.** Qdrant points carry only filter fields and a content hash;
   chunk text, spans and URLs are read from PostgreSQL, so a citation never comes from a
   stale vector payload. Qdrant is spoken to over REST with httpx (no SDK), and an in-memory
   store with the same filter semantics backs the tests.
10. **Citations are checked by code, not trusted from the model.** The model sees evidence
   ids only; the server maps ids back to chunks, spans and PDF pages, rejects unknown ids,
   uncited claims and numbers absent from the cited text, retries once, then returns the
   evidence alone. Effective-date and review warnings are computed from metadata.
