# RaceControl AI

An independent Formula 1 regulatory intelligence application. It ingests public FIA
stewards' decisions, keeps them linked to their original PDFs, and (in later phases)
answers questions with verifiable citations.

> RaceControl AI is not an official FIA service, not a steward and not a substitute for the
> original decision documents. It has no affiliation with the FIA or Formula 1.

**Status:** Phase 1, Sprint 1 (foundation). See [PROGRESS.md](PROGRESS.md).

## What works now

- Discovery of FIA Formula One event documents from fia.com HTML into a JSONL manifest.
- Fetching under robots.txt rules (fia.com's 10-second crawl delay), with caching,
  limited retries, and a full stop on access denial or bot challenges.
- Deterministic parsing of stewards' decisions, with page/offset evidence spans for every
  field, plus validation, a quarantine for bad records, and idempotent persistence.
- A review CLI and a read-only API: `/api/v1/health`, `/incidents`, `/incidents/{id}`,
  `/coverage`. OpenAPI docs are at `/docs`.

## Setup (local, no Docker)

Requires Python 3.12+ (developed on 3.13).

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e "backend[dev]"
# optional, for the search index (~250 MB of packages, then ~2.3 GB model on first build):
.venv\Scripts\python -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
.venv\Scripts\python -m pip install -e "backend[embeddings]"
Copy-Item .env.example .env   # then set DATABASE_URL=sqlite:///./data/processed/racecontrol.db
cd backend
..\.venv\Scripts\alembic upgrade head
```

## Setup (Docker Compose, PostgreSQL + Qdrant)

```powershell
Copy-Item .env.example .env
docker compose up -d --build
```

The backend container runs migrations on start and serves on http://localhost:8000.
With Postgres running, the CLI on the host uses it too (DATABASE_URL in `.env`).

## Ingestion

Run from `backend/`:

```powershell
..\.venv\Scripts\python -m app.ingestion.cli discover --season 2025
..\.venv\Scripts\python -m app.ingestion.cli ingest --season 2025          # target categories
..\.venv\Scripts\python -m app.ingestion.cli ingest --season 2025 --limit 10 --categories collision
..\.venv\Scripts\python -m app.ingestion.cli report
..\.venv\Scripts\python -m app.ingestion.cli verify
..\.venv\Scripts\python -m app.ingestion.cli review list --status needs_review
..\.venv\Scripts\python -m app.ingestion.cli review show 12
..\.venv\Scripts\python -m app.ingestion.cli review approve 12 --note "checked against PDF"
```

Default target categories: collision, forcing off track, leaving the track and gaining an
advantage, unsafe rejoin, impeding (including no-further-action outcomes). Raw PDFs go to
`data/raw/` and are never committed.

## API

```powershell
..\.venv\Scripts\uvicorn app.api.main:app --reload
```

`GET /api/v1/incidents?season=2025&category=collision&outcome=no_further_action`.
Synthetic fixtures are excluded unless `include_synthetic=true`, and superseded or rejected
records are excluded unless `include_inactive=true`.

## LLM providers

Gemini (free tier) is the primary provider, with Groq as a fallback. Both use free keys:

1. Gemini: create a key at https://aistudio.google.com/apikey. Do not set up billing.
2. Groq: create a key at https://console.groq.com/keys. The free plan is the default.
3. Put them in `.env` as `GEMINI_API_KEY=` and `GROQ_API_KEY=`, and never in code or chat.
4. Check with `..\.venv\Scripts\python -m app.ingestion.cli llm ping` (one tiny request).

Paid usage is never enabled automatically. With `LLM_ALLOW_PAID=false` (the default),
paid-only Gemini models are refused, Groq paid service tiers are never requested, and
every provider must have positive local caps. When caps or provider quotas run out,
the next provider is tried. If none is available the API returns
`503 llm_unavailable` with `Retry-After`. Usage per provider is at
`GET /api/v1/llm/usage` and `cli llm usage`.

Privacy: on Gemini's free tier, Google may use prompts and responses to improve its
products.

## Tests

```powershell
python scripts/make_synthetic_fixtures.py   # optional: tests generate their own copy
cd backend
..\.venv\Scripts\ruff check app tests ../scripts
..\.venv\Scripts\mypy app
..\.venv\Scripts\python -m pytest -q
```

The tests are offline. They use generated synthetic PDFs (season 2099, invented names, each
page stamped "SYNTHETIC FIXTURE - NOT AN FIA DOCUMENT") and synthetic HTML.

## Documentation

- [docs/architecture.md](docs/architecture.md): modules, data flow, key decisions
- [docs/source_registry.md](docs/source_registry.md): sources, access rules, provenance
- [CLAUDE.md](CLAUDE.md): working context for coding sessions

## Limitations

- Only stewards' decisions are ingested so far. Regulation texts arrive in Sprint 2, so rule
  references are stored as raw text and marked `unresolved`.
- Fine-grained facts (overlap, corner phase, contact) are not extracted yet.
- Publication times are stored as printed ("CET"), with the raw string kept.
