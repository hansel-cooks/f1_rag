# CLAUDE.md: RaceControl AI working context

## Session rules (from the project owner)
- At the start of every session, read this file and PROGRESS.md before changing anything.
- Update both after every significant milestone and before ending a session. Keep them
  concise and consistent with the actual code.
- Never mark a task complete unless its acceptance criteria were tested successfully.
- Open bugs and deferred fixes live in PROGRESS.md under "Fix list"; check it before new work.
- The implementation contract is the "RaceControl AI Phase 1" specification (v1.0,
  5 Dec 2026). Work sprint by sprint; start a sprint only after the previous gate passes.

## Objective and scope
Independent F1 regulatory intelligence app: ingest public FIA stewards' decisions and
versioned regulations, answer questions with verifiable citations, retrieve comparable
incidents, and produce clearly labelled independent assessments (FR-01..FR-06).
Phase 1 starts with the 2025 season: collisions, forcing off track, leaving the track and
gaining an advantage, unsafe rejoin, impeding, including no-action outcomes. Out of scope:
live streaming, telemetry reconstruction, video analysis, strategy prediction. The product
is not an official steward.

## Stack
Python 3.12+ (3.13 locally), FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, PostgreSQL 16 via
compose (the default in .env; tests use temporary SQLite), httpx, BeautifulSoup, pdfplumber, pytest, ruff, mypy.
Also in use: Qdrant (local), sentence-transformers (BGE-M3), BM25, RapidFuzz, the LLM
adapters with a fake provider, Next.js + TypeScript + Tailwind, Transformers.js, Playwright.
Not decided yet: a reranker.

## Repository layout
```
backend/app/{api,core,schemas,db,ingestion,llm,retrieval,ask}  # steward/ comes later
backend/alembic/versions/                     # 0001 initial, 0002 penalty recipient, 0003 llm_calls, 0004 chunk text, 0005 ask_traces, 0006 chunk_vectors
backend/tests/                                # offline; synthetic fixtures only
frontend/app/{page,Answer,Precedents,ModelPanel}.tsx, frontend/lib/{api,chats,examples,acronyms,useEmbedder,useServerStatus,useLlmConnection,embed.worker}.ts  # Next.js 16 UI
frontend/lib/embedding.json  frontend/lib/examples.json (saved example answers)  frontend/scripts/copy-ort.mjs (ONNX runtime -> public/ort/, ignored)  frontend/scripts/readme-screenshot.mjs
frontend/e2e/ + playwright.config.ts (mocked API + embedder, installed Chrome, desktop + mobile)
backend/Dockerfile (slim prod image)  render.yaml  backend/.env.production.example  .github/workflows/ci.yml
data/manifests/ data/eval/ (committed)  data/fixtures/  data/raw/ data/processed/ data/cache/ (ignored)
scripts/make_synthetic_fixtures.py  scripts/make_example_answers.py (regenerates frontend/lib/examples.json)
docs/architecture.md  docs/source_registry.md  docs/deployment.md  docs/img/screenshot.png (README)
```
Do not create empty placeholder modules for later sprints.

## Conventions
- Modular monolith. Ingestion never runs inside request handling.
- Typed interfaces: `SourceAdapter` protocol (adapters/base.py); parser returns dataclasses
  with per-field `Span`s; Pydantic validates before persistence.
- All timestamps are stored in UTC. Times printed in a decision (incident/decision time)
  are local track time, kept as printed.
- ruff (line length 110), mypy clean, pytest green before calling anything done.
- JSON logs via `app.core.logging.log(logger, level, msg, **fields)`; keys that look like
  secrets are redacted.
- API errors use `{code, message, trace_id}`; every response has `x-request-id`.

## Key decisions (rationale in docs/architecture.md)
1. Deterministic parser for the labelled FIA decision layout; LLM extraction only later,
   for fine-grained facts.
2. Document identity = (source_url, sha256). Re-runs are no-ops unless the parser version
   changes (`PARSER_VERSION` in parser.py: bump it whenever parsed output changes).
   New bytes at the same URL supersede the old document; old decisions are kept as
   `superseded`.
3. Summons are allegations: classified separately, never turned into incidents.
4. Other-party car numbers resolve to drivers only when unambiguous within the season,
   marked `driver_source='car_number_same_season'`.
5. Portable migrations (batch mode, no PG-only types) so SQLite and Postgres both work.
   Relative DATA_DIR resolves against the repo root.
6. A missing Fact line falls back to the FIA listing title, and the record goes to review.
7. LLM layer (`app/llm/`): provider-independent `LLMRequest`/`LLMResponse` + typed errors.
   Gemini primary, Groq fallback, fake for tests; plain httpx, no SDKs. Every call is a row
   in `llm_calls` (tokens, status, prompt hash, never prompt text). Local caps and quota
   cooldowns are read from that table. Gemini's daily window resets at midnight Pacific;
   Groq uses a rolling 24 h window. Quota/outage/auth errors fall back; blocked or invalid
   output does not. All providers down → 503 `llm_unavailable` with Retry-After.
   `LLM_ALLOW_PAID=false` refuses non-free Gemini models and zero (unlimited) caps; Groq
   `service_tier` is never sent. Gemini key goes in the `x-goog-api-key` header, not the URL.
   BYOK (`app/llm/byok.py`, `LLM_BYOK=off|optional|required`; production `required`): users
   send provider/model/key with each /ask (Gemini, Groq, OpenAI, Anthropic, OpenRouter; fixed
   endpoints, no base-URL parameter). A provider client is built per request and closed;
   keys are SecretStr, never stored, logged or echoed, and error text is scrubbed. Rows are
   `llm_calls.provider='user:<id>'` (no caps/cooldowns). No fallback to server keys: no key
   or a failing provider -> evidence_only. `POST /llm/models` checks a key via the provider's
   model list (no tokens). The page keeps the key in tab memory only, 30 min idle expiry.
   No LiteLLM (owner decision 2026-12-06: two PyPI supply-chain compromises in 2026, heavy deps).
8. Regulations (`regparser.py`, `regulations.py`, `REG_PARSER_VERSION`): F1SR issues and the
   Appendix L edition (Chapter IV only, English = right half of each page). Issues are
   `effective_date_status='unverified'` (fia.com gives publication dates only). Links pick
   the latest issue published on/before the decision (`candidate`) or else the earliest
   later one (`candidate_later`); only a verified [from, to) gives `resolved`. Never present
   a candidate as the confirmed applicable version.
9. Retrieval (`app/retrieval/`, `CHUNKER_VERSION`): chunks built from evidence spans
   (articles by sub-article; decisions as fact / outcome / reason, facts embedded apart from
   outcomes), <=700 est. tokens, 60 overlap. BGE-M3 dense vectors in Qdrant via plain httpx
   (`rc_chunks__<model>`, point id = chunks.id, payload = filter fields only; text and
   citations always come from SQL). Builds are offline and idempotent (re-embed only changed
   text). Exact article references outrank dense hits; identical wording across issues is
   merged to the newest issue. Synthetic chunks excluded unless asked.
   Production index: bge-small-en-v1.5 (384 d, CLS, query prefix), queries embedded in the
   browser (`frontend/lib/embed.worker.ts`, settings in `frontend/lib/embedding.json`, which
   must match `backend/.env.production.example`; a test checks). Client vectors are untrusted
   (`retrieval/query_vector.py`). `QUERY_EMBEDDING=client|server|either`; the BGE-M3
   collection stays for rollback. Eval: `retrieval.cli eval` on `data/eval/retrieval_2025.jsonl`.
   Hybrid (`RETRIEVAL_MODE=hybrid`, production): BM25 over `chunks.embed_text`
   (`retrieval/lexical.py`, pure Python + numpy, filters via the store's payloads) fused with
   dense by weighted RRF (RRF_K=10, LEXICAL_WEIGHT=0.7, tuned on the eval). Keyword-only hits
   count only when some hit passed the dense floor (`ask/service.relevant`). Hits are hydrated
   in bulk (~15 SQL statements per /ask).
   /ask takes 5 article + 4 decision hits; the dense score floor is model-specific
   (`DENSE_MIN_SCORE`: 0.64 for bge-small, default 0.5 for BGE-M3). Decisions filtered by a
   named driver and a named event skip the floor. `eval --router` applies the /ask analysis;
   `data/eval/query_understanding_2025.jsonl` covers misspellings, venues, abbreviations.
   Production vectors live in Neon Postgres (owner decision 2026-12-06, no Qdrant Cloud):
   `VECTOR_STORE=sql` -> `retrieval/sqlstore.py`, table `chunk_vectors`, exact cosine in
   numpy, no pgvector extension. Local Qdrant stays for development and rollback.
10. /ask (`app/ask/`): deterministic router (`names.py`: venues, nicknames, codes, car
   numbers, RapidFuzz misspellings only when nothing matched exactly; ambiguity -> note, no
   filter; `terms.py` + `acronyms.json` spell out abbreviations, same rules in
   `frontend/lib/acronyms.ts`) -> evidence E1..En (fenced, untrusted) -> JSON
   claims -> server-side citation validation (ids exist, each claim cited, numbers present
   in cited text) -> one retry -> evidence_only. Never return a citation that was not
   validated. Warnings come from metadata, not the model. `ask_traces` stores a question
   hash, never the question. Gemini thinking defaults to `GEMINI_THINKING_LEVEL=low`
   (thought tokens count against the output cap).
   Follow-ups (`followup.py`, deterministic): the browser keeps chats (localStorage,
   `frontend/lib/chats.ts`; the server stores no conversations) and sends `history` (<=4
   earlier questions, never answers) + `context_embedding` (previous + "\n" + question).
   Openers, pointers ("that rule"), pronouns without antecedent or very short questions are
   follow-ups: event/driver/season are inherited unless the question names its own. Earlier
   questions are prompt context, not evidence (validation accepts their numbers). Articles
   cited in matched decisions are added as `linked_article` hits (`LINKED_ARTICLES=2`).
11. Public hosting (Vercel page + Render free API + Neon). `app/api/protect.py` is pure ASGI
   middleware: per-IP and global rate limits, 64 KiB body cap, /ask concurrency cap,
   security headers; client IP from `CLIENT_IP_HEADER` (Render: cf-connecting-ip; Render's
   last X-Forwarded-For entry is client-controlled), X-Forwarded-For via `TRUSTED_PROXY_HOPS`
   only as fallback. Live: https://f1-rag.vercel.app + https://racecontrol-api.onrender.com,
   deployed from github.com/hansel-cooks/f1_rag `main` (pushes deploy: ask first).
   `/llm/usage` needs `ADMIN_TOKEN`. Production settings live in `.env.production.example`
   and `render.yaml` (a test keeps them equal; secrets are `sync: false`, never committed).
   The image is slim (no torch), non-root, migrates at start. The page sends a CSP from
   next.config.ts; the ONNX runtime is served from our origin, never a CDN.
12. Precedents (`retrieval/precedents.py`, `GET /incidents/{id}/similar?k=`): cosine of the
   decisions' fact vectors (`decision_fact` chunks, outcomes never used for matching) +0.05
   same category +0.05 shared cited article; every component returned, `same_event` flagged.
   Active, non-rejected, parsed records only; real incidents never get synthetic matches.
   Stores expose `vectors(ids)`. The page shows them under the first answer that cites a
   decision. Saved example answers (`frontend/lib/examples.json`, from
   `scripts/make_example_answers.py` via the real /ask with the server's free-tier keys and
   public example questions only) are labelled as saved and open without an API call when
   no model is connected; regenerate them when the corpus or prompt changes. The page pings
   `/health` on load and shows a "starting the server" banner while Render wakes.

## Data sources and ingestion rules
- FIA F1 documents: discover from HTML (championship → season option → event options →
  `li.document-row`). Never guess URL patterns. A curated manifest is the fallback.
- fia.com robots.txt sets `Crawl-delay: 10`, which overrides the 1 req/s default. The client
  enforces an HTTPS host allowlist and stops on 401/403/429 or a bot challenge (matching
  `<title>` or challenge scripts; normal pages contain "boost_captcha", which is not a
  challenge).
- Record provenance: URL, source page, title, doc no, published_at (+ raw "CET" string),
  fetched_at, sha256, parser version, status.
- Raw PDFs stay in data/raw (git-ignored); never commit or bundle the corpus.
- Failures stay in the manifest and in documents (`fetch_failed`, `quarantined`).
- Regulations: from fia.com/regulation/category/110 (F1) and /123 (ISC), whose groupings are
  sibling `view-grouping-header` + `view-grouping-content` blocks. Manifest
  `data/manifests/fia_regulations_<season>.jsonl`. The source repeats some sub-article
  numbers (2025 Issue 5: 23.6, 58.8); they stay under one path with a parse warning.
- Synthetic fixtures: season 2099, invented names, footer "SYNTHETIC FIXTURE - NOT AN FIA
  DOCUMENT", `is_synthetic=true`; excluded from real results by default.

## Frontend design rules (Sprint 2+)
F1-inspired original palette: red #E10600, navy #15151E, white, neutral greys (verify
against formula1.com first). Chakra Petch headings + Saira body (owner choice 2026-12-06,
self-hosted via @fontsource; was Barlow Condensed + Source Sans 3); no Inter/Roboto.
Red/navy gradients are allowed (owner 2026-12-06): utilities `bg-header`, `bg-red-grad`,
`bg-navy-grad`, `stripe-red`, `card-rule` in globals.css. No purple/indigo gradients,
glowing orbs, glassmorphism, emoji icons, fat
coloured left borders, or uniform 3/4-card grids. Plain copy, no invented stats. Subtle
motion that respects reduced motion. Compact timing-board tables, neutral outcome labels,
accessible contrast, keyboard navigation, loading/empty/error states. Never show synthetic
records as real, and never show a citation the backend did not validate. Do not copy F1/FIA
logos or imply affiliation.

## Commands (run from backend/ with the repo venv)
```
..\.venv\Scripts\alembic upgrade head
..\.venv\Scripts\python -m app.ingestion.cli discover --season 2025
..\.venv\Scripts\python -m app.ingestion.cli ingest --season 2025 [--limit N] [--categories a,b]
..\.venv\Scripts\python -m app.ingestion.cli review list|show|approve|reject ...
..\.venv\Scripts\python -m app.ingestion.cli report
..\.venv\Scripts\python -m app.ingestion.cli regulations discover|ingest|resolve|list [--season 2025]
..\.venv\Scripts\python -m app.ingestion.cli verify          # re-check records against stored PDFs
..\.venv\Scripts\python -m app.ingestion.cli llm status|usage|ping   # ping sends one real request
..\.venv\Scripts\python -m app.retrieval.cli build|status|search "query" [--kind article|decision]
..\.venv\Scripts\python -m app.retrieval.cli eval [--vectors browser_vectors.json]   # recall@k / MRR
..\.venv\Scripts\uvicorn app.api.main:app --reload        # docs at /docs
..\.venv\Scripts\ruff check app tests ../scripts ; ..\.venv\Scripts\mypy app ; ..\.venv\Scripts\python -m pytest -q
docker compose up -d --build                              # Postgres + Qdrant + slim backend on :8000 (no server embedder)
# frontend/: npm run dev (NEXT_PUBLIC_API_BASE, default http://localhost:8000); npm run build; npx tsc --noEmit
# frontend/: npm run test:e2e   (Playwright; reuses npm run dev on :3000; CI=1 uses next start after a build)
# .claude/launch.json: api-local (venv API on :8001 in production embedding mode: no server
#   embedder, bge-small, QUERY_EMBEDDING=client) + web (:3000 -> :8001; ?cpu=1 forces WASM)
#   + web-prod (next build + start on :3001, production CSP)
```

## Environment
- Docker Desktop is installed; `docker` is not on Git Bash's PATH. Use PowerShell or prepend
  `C:\Program Files\Docker\Docker\resources\bin` (builds need its credential helper).
- The user's Docker Desktop login is theirs; nothing here needs it, so leave it alone.
- Production database: Neon (Singapore, PG 18), URL in `.env` as `NEON_DATABASE_URL` only
  (never print it, never put it in DATABASE_URL, launch.json or commits). Use it only for
  explicit migration/verification commands; drop `-pooler` from the host for pg_dump/restore.
  Run Postgres clients from the `rag-postgres-1` container (Git Bash: `MSYS_NO_PATHCONV=1`).
  From this machine a round trip is ~390 ms, so anything against Neon is slow here.
  Local backups go in `data/backups/` (git-ignored).
- Embeddings: torch 2.15 CPU + sentence-transformers 6.3 in .venv; BGE-M3 cached in
  ~/.cache/huggingface. Use HF_HUB_OFFLINE=1 after the first download; if a download fails in
  Xet, set HF_HUB_DISABLE_XET=1. CPU only (the Intel Arc iGPU is not used).

## Avoid
- Fabricating data, URLs, API responses, citations, metrics or official decisions.
- Getting around robots rules, authentication or bot challenges; scraping Ask the Stewards answers.
- Treating summons/allegations as confirmed infringements; guidelines as binding rules;
  "video reviewed" as possession of video evidence.
- Bias claims from raw penalty frequencies; letting an LLM produce counts or SQL.
- Enabling paid LLM usage, raising caps past free limits, or sending user-sensitive text to
  Gemini's free tier (Google may use free-tier prompts to improve its products).
- Kubernetes, graph DBs, message brokers, autonomous agent loops in Phase 1.
