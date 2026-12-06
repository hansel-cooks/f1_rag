# PROGRESS

_Last updated: 2026-12-06 (deployed through S3.3; S3.4 saved examples, precedents, new UI done locally)_

## Current focus: public deployment (owner request, 2026-12-06)
Sprint 3 and all feature work (fuzzy search, Fix list items, new sources) are paused.
Target: Vercel (page) + Render free (API) + Neon (Postgres, vectors in a plain table), query
embeddings computed in the browser (Transformers.js), LLM calls with the user's own key
through our own httpx adapters (no LiteLLM). No paid services without the owner's approval;
the owner's LLM keys are never used in production.

Phases (each needs tests + doc updates before it is ticked):
- [x] 1. Browser embeddings (2026-12-06). Evidence:
  - Labelled set `data/eval/retrieval_2025.jsonl` (30 article + 24 decision questions) and
    `retrieval.cli eval`. `rc_chunks__baai-bge-small-en-v1-5` built beside BGE-M3 (kept).
  - BGE-M3 recall@5 0.981 / MRR 0.924; bge-small 0.944 / 0.868 (within the proposed 10%).
    Article recall@4 drops 0.967 -> 0.867 (browser q8: 0.833); decisions 1.0 for all.
  - Browser vectors vs Python: fp32/fp16 cosine 1.0000 and identical metrics; q8 min 0.9949.
  - /ask accepts `query_embedding`, validated as untrusted (model, dims, finite, unit norm;
    codes embedding_required / _model_mismatch / _invalid). `EMBEDDING_PROVIDER=none` needs no
    torch. Page: Web Worker, WebGPU fp16 -> WASM q8 fallback, download progress, retry, `?cpu=1`.
  - Browser pane, API in client mode with no server embedder: WebGPU desktop answered the
    rejoin question citing F1SR 33.3; CPU path on a 375 px mobile viewport answered the
    Tsunoda Qatar question citing its decision (facts / outcome / reason). Model files come
    from huggingface.co. (Correction found in phase 3: Transformers.js loads the ONNX runtime
    from cdn.jsdelivr.net unless `wasmPaths` is set; it is now served from our origin.)
  - Owner accepted bge-small and ARTICLE_K=5 (2026-12-06). Score floor made a setting
    (`DENSE_MIN_SCORE`, 0.64 for bge-small): bge-small scores run higher than BGE-M3, so 0.5
    let off-topic text through ("football world cup" 0.63, "weather in Monaco" 0.66). All 54
    labelled correct hits score >= 0.666. Checked in the page: a pizza question now returns
    insufficient_evidence with 0 passages and no LLM call. 178 tests pass.
- [x] 2. Bring-your-own-key LLMs (2026-12-06), own httpx adapters instead of LiteLLM (owner
  decision: LiteLLM had PyPI supply-chain compromises in Mar and Oct 2026; 55 MB + boto3 etc.).
  - Providers: Gemini, Groq, OpenAI, Anthropic (Messages API 2026-10-21, output_config.format),
    OpenRouter (require_parameters). Fixed endpoints; model names validated (Gemini's goes in
    the URL path). `POST /llm/models` checks a key via the free model list; `GET /llm/providers`.
  - Per-request client, closed after; SecretStr; error text scrubbed of keys; usage rows
    `user:<provider>` without caps/cooldowns; `LLM_BYOK=required` never builds the server
    service and answers sources-only without a key; a failing user provider -> evidence_only.
  - Tests (test_byok.py, 20): request shapes and error mapping per provider, endpoint
    pinning, scrubbing, 16 concurrent requests each sending only their own key, no key in
    logs / llm_calls / ask_traces / responses, required mode never touching server keys.
    198 tests pass, ruff + mypy clean, next build ok.
  - Browser pane (API with LLM_BYOK=required): panel renders; no key -> sources only with a
    clear banner; a fake key sent to OpenAI came back "rejected"; the key appears nowhere in
    the server log. Not yet tested with a real user key (needs the owner's test key, phase 5).
- [x] 3. Production hardening (2026-12-06).
  - Vectors: `VECTOR_STORE=sql` keeps them in `chunk_vectors` (migration 0006, float32 bytes,
    exact cosine in numpy; no pgvector extension needed, works on SQLite too). The 54-question
    eval on local Postgres matches Qdrant exactly (bge-small 0.944 / 0.868). test_sqlstore.py.
  - `app/api/protect.py` (pure ASGI, test_protect.py): per-IP limits (ask 6/min + 60/h,
    /llm/models 10/min, other 120/min) and a global ask limit 60/min -> 429 + Retry-After;
    64 KiB body cap (length header or streamed) -> 413; at most 4 concurrent /ask -> 503 busy;
    security headers (CSP default-src 'none' on the API, HSTS, nosniff, DENY, no-referrer,
    no-store on /ask and /llm); client IP from `CLIENT_IP_HEADER` / `TRUSTED_PROXY_HOPS`.
    `/llm/usage` needs `ADMIN_TOKEN` (404 when unset, 403 wrong); CORS refuses "*"; generic
    500 handler returns `internal_error` with a trace id.
  - `DATABASE_URL` postgres:// and postgresql:// are switched to psycopg 3 (Neon's format).
  - Slim image (backend/Dockerfile): python:3.12-slim, no torch, uid 10001, $PORT, migrations
    at start (Render free has no pre-deploy step), one worker. Built and run against local
    Postgres: health ok with 1954 SQL vectors, headers present, usage 404, foreign origin
    refused, `id` = app. `.dockerignore` keeps .env out of the context. `render.yaml`
    (free web service, health check, secrets `sync: false`); a test keeps it in step with
    `.env.production.example`.
  - Page: CSP + security headers in next.config.ts. ONNX runtime copied to public/ort/ by
    scripts/copy-ort.mjs (prebuild/predev) and set as `wasmPaths`, so no CDN script source.
    Production build in the browser pane, Cache Storage cleared: WebGPU and `?cpu=1` both
    load the model from huggingface.co with no CSP violations; a sources-only ask works.
  - CI: backend (ruff, mypy, pytest), image build + non-root check, frontend (npm ci
    --ignore-scripts, tsc, build); read-only token. Not yet run on GitHub (nothing pushed).
- [x] 4. Data and vectors to Neon (2026-12-06). Neon project in AWS ap-southeast-1
  (Singapore), PG 18. URL only in the git-ignored .env (`NEON_DATABASE_URL`).
  - Local backup first: `data/backups/racecontrol_local_20261206.dump` (pg_dump -Fc, 2.6 MB,
    sha256 2527419d...8d9c), 20 tables.
  - pg_restore (no owner/privileges, single transaction, stop on error), skipping the data
    of llm_calls (16 local test calls) and ask_traces (19 local hashes).
  - Verified: alembic 0006 (head) via the pooled URL with psycopg 3; all 18 content tables
    match local in row count and an MD5 over every row (1954 chunks, 1954 vectors, 2897
    spans, 2006 articles, 72 decisions...); health ok. Production page (next build, CSP) on
    an API backed by Neon: the Tsunoda Qatar question returned its decision (sources only).
    Retrieval: the 54 eval questions (bge-small vectors) give identical top-10 chunk ids and
    scores (max difference 0) from Neon and local SqlVectorStore, so the local eval (recall@5
    0.944, MRR 0.868) holds on Neon. The full `retrieval.cli eval` was stopped after 55 min:
    it is round-trip bound from here (see latency below).
  - Latency found: one /ask runs 105-242 SQL statements (lazy loading; fixed in S3.1: 15). From this machine
    (~390 ms round trip) that is ~50 s; the API must run in Singapore next to Neon (render.yaml
    region set). Fewer statements (eager loading) is a follow-up, not needed for launch.
  - The owner pasted the connection string in chat: reset the Neon password after setup
    and update .env and Render.
- [ ] 5. Deploy from GitHub, end-to-end tests, deployment and rollback docs. (in progress)
  - Live 2026-12-06: page https://f1-rag.vercel.app (Vercel, root `frontend`), API
    https://racecontrol-api.onrender.com (Render Blueprint, free, Singapore), Neon Singapore.
    Repo github.com/hansel-cooks/f1_rag (public), `deploy` pushed to `main`; CI passed on GitHub.
  - Checked live: health ok (1954 vectors); page loads, WebGPU model, rejoin question returns
    9 sources (server 1.9 s); page CSP/HSTS/nosniff/DENY/COOP present; ORT runtime served as
    application/wasm from the site; API headers present; foreign-origin preflight 400; 70 KB
    body 413; /llm/usage 403 without token (ADMIN_TOKEN is set).
  - Found: Render's last X-Forwarded-For entry is client-controlled (12 requests with
    different fake values never hit the 10/min limit; the same fake value did). Cloudflare
    blocks client-supplied CF-Connecting-IP (403). Fix: `CLIENT_IP_HEADER=cf-connecting-ip`
    (validated as an IP, XFF only as fallback). Pushed (afd3920, CI green); live re-test:
    12 requests with different fake X-Forwarded-For values -> 10 x 422 then 429. Fixed.
  - Found: the owner's Gemini key check showed "Google Gemini gave HTTP 400". Google answers an
    invalid key with 400 INVALID_ARGUMENT / API_KEY_INVALID (reproduced with a fake key), and
    we only mapped 401/403. Fix 5a52311: key error reasons map to llm_key_rejected, and other
    provider errors show the provider's scrubbed message. Live
    (CI green): a fake key now returns 400 llm_key_rejected "Google Gemini rejected this API
    key: API key not valid...". The owner's own key returns 403 PERMISSION_DENIED /
    ACCESS_DENIED from Google directly (account or project not allowed to use the Gemini API,
    e.g. a Workspace account); suggested Groq or a key from a personal account in AI Studio.
  - Still to do: real-key BYOK answer (owner: check the key with the PowerShell command in the
    chat, or create a new one in AI Studio); reset the Neon password (owner), update .env +
    Render.

Open owner decisions: FIA terms of use for public excerpts (not found on fia.com yet).
Decided 2026-12-06: vectors in Neon Postgres instead of Qdrant Cloud, implemented as a plain
table searched in numpy, no pgvector extension (free Qdrant clusters are
suspended after 1 week unused and deleted after 4; the 1954 x 384 vectors are ~3 MB, one
fewer account). Local Qdrant stays for development and BGE-M3 rollback.

Open after phase 3: a real-key BYOK test (owner's key, phase 5); script-src keeps 'unsafe-inline'
(Next's inline bootstrap; nonces would make every page dynamic); Turbopack also emits an
unused 27 MB wasm copy into .next/static/media; FastAPI OpenTelemetry deprecation warning.

Free-tier facts checked 2026-12-06: Render free 512 MB / 0.1 CPU, sleeps after 15 min idle
(~1 min wake); Neon free 1 GB per project (our DB is 18 MB), sleeps after 5 min; Qdrant Cloud
free 1 GB RAM / 4 GB disk, suspended after 1 week unused and deleted after 4 weeks; Vercel
Hobby $0, 100 GB transfer. bge-small-en-v1.5: 384 dims, 512 tokens, MIT; q8 ONNX 34 MB.

## Sprint 3 (started 2026-12-06, owner roadmap)
Owner roadmap (2026-12-06): query understanding (fuzzy names, aliases), hybrid retrieval
(BM25 + RRF + light reranking), conversational RAG, Reddit community view, precedents,
independent assessments, penalty statistics, 2024 and 2021 coverage, chat UI, Playwright.
Not LiteLLM (owner). Reddit needs an approved Reddit API app on the owner's account first.

- [x] S3.1 Hybrid retrieval (BM25 + weighted RRF), measured. `app/retrieval/lexical.py`,
  `RETRIEVAL_MODE=dense|hybrid` (production: hybrid), `retrieval.cli eval|search --mode`.
  - Eval (54 questions, bge-small): dense r@1 0.815 / r@5 0.944 / r@10 1.0 / MRR 0.868;
    plain RRF (k=60, w=1) 0.852 / 0.907 / 0.981 / 0.884 (worse r@5); tuned k=10, w=0.7:
    0.833 / 0.963 / 1.0 / 0.880 (articles r@5 0.900 -> 0.933; decisions stay 1.0). Grid of
    15 settings; each step is ~1 question, so gains are indicative.
  - Relevance gate (`ask/service.relevant`): exact or dense >= DENSE_MIN_SCORE; keyword-only
    hits only when the question is on-topic (another hit passed) and >= 2 terms match.
    Off-topic checks unchanged (pizza, laptop, "weather in Monaco": 0 hits).
  - Known gap: short acronym queries ("DRS detection zone") rank the right rule (F1SR 22.1,
    driver adjustable bodywork) 2nd, but its cosine 0.53 is under the floor, so nothing is
    returned. Fix planned in query understanding (acronym expansion), not by lowering the floor.
  - Hydration in bulk: SQL statements per /ask 105-242 (dense) / 146-369 (hybrid before) ->
    15. Removes most of the Neon round trips.
  - Reranking: not added yet. A cross-encoder (bge-reranker) does not fit 512 MB with the
    API; options to measure next: rerank in the browser, or none.
  - Tests: test_lexical.py (tokenizer, BM25 + filters, exact first, same filter semantics as
    dense, SQL-store index, gate). 223 pass. Deployed 2026-12-06 (0c49644); checked live: a
    question where the modes disagree ranks F1SR 45.1 first, as hybrid does (1.7 s).
- [x] Fix (2026-12-06, owner report): an OpenRouter answer came back "did not return a usable
  answer (InvalidResponseError)". `llm_calls` on Neon showed the cause: the page had
  preselected the alphabetically first model, aion-labs/aion-2.0, which is paid and supports
  only JSON mode (not a schema, not max_completion_tokens); OpenRouter answered 404 "No
  endpoints found that can handle the requested parameters" (refused, so nothing billed).
  Now: OpenRouter gets `max_tokens`, and on that 404 retries once in JSON mode with the schema
  in the system prompt (answers still validated server-side); fenced JSON is accepted; free
  models are listed first (schema-capable first) and the page never preselects a paid model;
  paid models are labelled "(paid)"; the warning shows the provider's (scrubbed) reason.
  233 tests pass. Not yet tried with a real OpenRouter key (owner).
- [x] Real-key BYOK on the live site (owner, 2026-12-06): Groq returned a written answer with
  validated citations. OpenRouter after the fix above: not yet re-tried.
- [x] S3.2 Query understanding (2026-12-06). `app/ask/names.py`, `app/ask/terms.py`,
  `acronyms.json` (copy in frontend/lib, test keeps them equal), RapidFuzz 3.14.7 (pinned).
  - Events by name, venue or country (table `CIRCUITS`), accents ignored ("Sao Paulo").
    Drivers by full name, unique surname / first name (first names that are ordinary words,
    e.g. "Max", "Lance", only when capitalised), nicknames, timing codes (upper case, not in
    all-caps questions) and car numbers (season-unique, from `driver_aliases`). Candidates are
    limited to the season's drivers when a season is known.
  - Fuzzy only when nothing matched exactly: 1-3 word spans vs names of 5+ letters, same first
    letter, ratio >= 85, clear winner (3 points), not a longer word starting with the name
    ("stroller"). Known events with no data (e.g. Australian GP) are noted and never
    fuzzy-read as another event ("Austrian"). Ambiguity -> note, no filter.
  - Search text = question + spelled-out abbreviations + fuzzy-corrected names (keyword
    search); the browser embeds the question with abbreviations spelled out (same rules,
    `frontend/lib/acronyms.ts`, checked identical on 25 strings). "DRS detection zone" now
    returns F1SR 22.1 (dense 0.53 -> 0.68). A reverse expansion ("virtual safety car" ->
    +VSC) was tried and dropped: it cost a05 its top-5 place.
  - Decisions filtered by both a named driver and a named event pass the score floor (the
    question is about exactly them): "Why was Tsunada penalised at Lusail?" returned nothing
    (browser vector of the misspelt question under 0.64), now his Qatar sprint decision.
  - Eval: `retrieval.cli eval --router` applies the /ask analysis. Main set unchanged
    (0.833 / 0.963 / 1.0 / 0.880; old router identical). New set of 14 reworded questions
    (`data/eval/query_understanding_2025.jsonl`, labels copied from the main set): no router
    r@5 0.857 / MRR 0.832 -> 0.929 / 0.938 (articles 0.50 / 0.41 -> 0.75 / 0.78; decisions
    1.0 either way, so filters add precision there, not recall). Remaining miss q03 (VSC
    speed, F1SR 56.5 at rank 8): near-tie among Article 56 sub-articles, as a05 before.
  - Tests: test_query_understanding.py (8) + gate test in test_ask.py. 232 pass. Browser
    pane (local API in production mode): both questions above checked. Deployed (fe61881).
- [x] S3.3 Follow-up questions + chat UI (2026-12-06, deployed f4879c3; CI green incl. Playwright).
  - Live check (no key): Tsunoda Qatar -> "Which rule did he break?" was read as a follow-up
    and kept Qatar Grand Prix 2025 + Yuki Tsunoda.
  - The browser keeps chats in localStorage (`frontend/lib/chats.ts`, 30 chats x 30 turns,
    oldest dropped when storage is full); the server stores no conversations. Each /ask sends
    `history` (the chat's last <=4 questions, never answers; each <=1000 chars, 422 above) and
    `context_embedding` = embed(previous question + "\n" + question), abbreviations expanded.
  - `app/ask/followup.py` (deterministic): follow-up when the question opens with
    and/what about/..., points back ("that incident", "the same rule"), uses he/she/they with
    no antecedent, or is very short. Inherits event, driver and season along the chain unless
    the question names its own; a pronoun keeps the previous driver. Search text adds the
    previous question; the context vector replaces the question vector. Earlier questions go
    into the prompt marked as context, not evidence; citation validation accepts numbers
    from them. First warning: "Read as a follow-up ... kept X (start a new conversation ...)".
  - Two-step retrieval: articles cited in matched decisions' outcome/reason text are added as
    exact hits (`retriever.articles_cited_in`, `LINKED_ARTICLES=2`, match `linked_article`).
  - Eval `data/eval/followups_2025.jsonl` (14 conversations, labels from the main set):
    question alone r@5 0.50 / MRR 0.283 -> with history 1.0 / 0.86
    (`eval --router [--ignore-history] --set ...`). Main set unchanged (0.833/0.963/1.0/0.880).
  - Page: chat thread (Question N · follow-up), New chat (sidebar + composer), saved chats
    with per-chat delete and "Delete all" with an inline confirm, Enter sends. The API key is
    still tab memory only (a Playwright test checks it never reaches storage).
  - Playwright (`@playwright/test` 1.65.1 pinned, installed Chrome via `channel: "chrome"`,
    no browser download): `frontend/e2e/`, 8 tests x desktop + mobile, API and embedding
    worker mocked. Runs in CI after `npm run build` (production CSP). Found and fixed a
    sidebar overflow (long titles pushed the delete button out of view) and a squeezed API
    key field on phones.
  - Tests: 248 backend (test_followup.py 15) + 16 browser. Browser pane: Tsunoda Qatar ->
    "Which rule did he break?" kept Qatar + Tsunoda -> "What does that rule say?" returned
    the linked article; chats persisted across reload.

- [x] S3.4 Interview-readiness pass (2026-12-06, local, not deployed). Owner order: first
  impression, README, precedents, UI (answer-quality eval skipped by the owner).
  - Saved example answers: `scripts/make_example_answers.py` runs the 3 example
    conversations through the real /ask (local DB, bge-small, hybrid, server free-tier keys;
    Gemini timed out, Groq gpt-oss-20b answered; waits out local per-minute caps) and saves
    only mode=answer responses with no synthetic citations to `frontend/lib/examples.json`.
    The Tsunoda example includes the follow-up "Which rule did he break?". Without a model the
    examples open instantly, labelled "Saved example answer, generated on ... with ...";
    with a model they are asked live.
  - Cold start: `lib/useServerStatus.ts` pings /health on load; after 2.5 s a banner says the
    server is starting (up to a minute), or that it is not responding after 6 tries.
  - Precedents: `GET /incidents/{id}/similar` (decision 12 in CLAUDE.md). Real data: Tsunoda
    Qatar sprint -> Antonelli same sprint (94%), Gasly Abu Dhabi, Hamilton Singapore, Doohan
    Bahrain (all 5 s), Hamilton Mexico (10 s). Page: "Comparable decisions" table under the
    first answer citing a decision. `vectors(ids)` added to Memory/Qdrant/SQL stores.
  - UI: Chakra Petch + Saira (owner choice), red/navy gradients (header, buttons, table
    heads, card rule), taller header with a one-line pitch, example questions as rows.
  - README: problem, Mermaid architecture, results table, trade-offs, screenshot
    (`frontend/scripts/readme-screenshot.mjs` captures `docs/img/screenshot.png`).
  - Tests: test_precedents.py (5); browser tests 24 (saved examples, live examples with a
    model, waking banner, precedents once per chat); production build + CSP checked.

## Sprint 2 (complete, local)
**Sprint 2, Vertical slice: complete (local only).** Sprint 1 passed its exit gate (details below).

### Sprint 2 progress
- [x] LLM adapter layer, tested offline (117 tests pass, ruff + mypy clean):
  provider-independent interface; Gemini (primary, free tier) and Groq (configurable
  fallback) over httpx; deterministic fake; server-side keys (SecretStr, header auth,
  never logged or stored); local per-minute/per-day request and token caps; usage ledger
  `llm_calls` (migration 0003, round-tripped on Postgres); quota cooldowns (Gemini daily
  reset at midnight Pacific); fallback rules; 503 `llm_unavailable` + Retry-After;
  `GET /api/v1/llm/usage`; CLI `llm status|usage|ping`; `LLM_ALLOW_PAID=false` guard.
- [x] Live check passed on 2026-12-05: `llm ping` returned schema-valid JSON from Gemini
  `gemini-3.8-flash` (header auth + `responseJsonSchema` confirmed on generateContent)
  and from Groq `openai/gpt-oss-20b` (strict json_schema). Real 429 bodies are not yet
  observed; the parsers handle the documented shapes defensively.
- [x] Fixed: log redaction hid token counts; tests read the developer's `.env`.
- [x] Regulation acquisition, article parsing and article links (2026-12-05; 132 tests pass,
  ruff + mypy clean). Evidence on PostgreSQL:
  - `regulations discover`: 2025 F1 Sporting Regulations Issues 1-5 and the 2025 Appendix L
    edition, all from fia.com listing links. Manifest `fia_regulations_2025.jsonl`.
  - `regulations ingest`: 6 parsed. F1SR 393-398 articles/sub-articles per issue; Appendix L
    Chapter IV 33 items (1-6 with lettered sub-items). 2006 articles in total.
  - `verify`: 2006 articles / 2251 article spans and 72 incidents / 574 spans re-checked
    against the stored PDFs: 0 problems.
  - Decision citation parser v4 (re-parse of all 72): lists ("Articles 2 b) and 2 d)"),
    "Art 2(d)", and two-family lines now parse. 79 citations: 25 `candidate` (F1SR, Issue 4
    before 30 Apr 2025, Issue 5 after), 50 `candidate_later` (Appendix L), 4 `not_ingested`
    (ISC Art. 12.2.1 i)), 0 unparsed, 0 not found.
  - Re-runs: regulations 6 unchanged, decisions 72 unchanged.
- [x] Chunking, embeddings and Qdrant dense retrieval (2026-12-05; 144 tests pass, ruff +
  mypy clean). Evidence on PostgreSQL + Qdrant 1.12.4:
  - `app.retrieval.cli build`: 1954 chunks (1738 article, 72 each decision fact / outcome /
    reason), max 700 estimated tokens, 51 split parts; 758 distinct texts embedded with
    BAAI/bge-m3 on CPU (28 min incl. model download) into `rc_chunks__baai-bge-m3`.
  - Re-run: 1954 unchanged, 0 embedded (17 s). Migration 0004 round-tripped on PostgreSQL.
  - `/api/v1/health` index: `ok`, 1954 vectors / 1954 chunks.
  - Spot checks (not an evaluation): "Article 33.3" returns F1SR 33.3 first (exact-article
    priority; identical wording in Issues 1-5 merged, newest issue shown); "more than one
    change of direction" -> Appendix L IV.2(b) first; impeding / unsafe-rejoin queries return
    matching 2025 decisions. Recall@5 / MRR are Sprint 3 work on a labelled query set.
- [x] Citation validation and `POST /api/v1/ask` (2026-12-05; 165 tests pass, ruff + mypy
  clean). Router (season / event / driver / article refs from DB names) -> 4 article + 4
  decision hits (dense floor 0.5, untuned; exact article refs always kept) -> Gemini JSON
  claims citing E1..En -> validation (ids exist, every claim cited, numbers present in the
  cited evidence) -> one retry -> else evidence_only. No evidence: insufficient_evidence
  without a model call. Warnings from metadata (unverified effective dates, rule version
  published after the event, unreviewed records, synthetic). `ask_traces` (migration 0005,
  round-tripped on PostgreSQL) stores retrieval ids, cited ids, model, attempts, latency,
  index version and a question hash (never the text).
- [x] **Sprint 2 exit criterion met on 2026-12-05**: real sourced questions answered end to
  end through the API with Gemini `gemini-3.8-flash`:
  - "Under the 2025 rules, when may a driver rejoin the track after leaving it?" -> 3 claims,
    all validated on the first attempt, citing F1SR Issue 5 Art. 33.3 (p. 41) and Appendix L
    IV.2(c) (p. 55), with the unverified-effective-date warning.
  - "Why was Yuki Tsunoda penalised at the Qatar Grand Prix?" -> router resolved event and
    driver; 4 validated claims (2 c) breach, track limits 3 times + black and white flag +
    a fourth time, 5 second penalty), checked by hand against the decision text.
  - Before two fixes, the second question was rejected once ("Car 22" not in the cited chunk;
    evidence labels now name the cars) and then truncated by Gemini (MAX_TOKENS: thinking
    tokens share the output cap; `GEMINI_THINKING_LEVEL=low` now, ask cap 4096). Output
    tokens fell from 1034 to 200 after the change.
- [x] Minimal web UI in `frontend/` (2026-12-05): Next.js 16.5 App Router, React 19.3,
  TypeScript 7, Tailwind 4.3, self-hosted fonts (@fontsource Barlow Condensed + Source Sans 3,
  no Google Fonts). One page: question box (season, published-on-or-before), claims with
  citation buttons, cited/retrieved sources table, citation drawer (`<dialog>`: source,
  section, issue, published, effective-date status, same-wording issues, pages, excerpt,
  link to the fia.com PDF `#page=N`), warnings, notice, loading / idle / error states, and a
  privacy notice about Gemini's free tier. Renders only citations the API returned; synthetic
  records are labelled. Palette checked against formula1.com CSS (#E10600; #15151e is
  `--f1rd-colour-surface-neutral-10`). `next build` and `tsc --noEmit` clean.
  Tested in the browser pane against the local-venv API on :8001: the rejoin question gave 3
  validated claims citing F1SR 33.3 p.41 and Appendix L IV.2(c) p.55 (106 s, including the
  ~60-90 s first-request model load); drawer opens with focus on Close, Escape closes it and
  returns focus; API stopped -> network_error message. No automated frontend tests yet
  (Playwright is Sprint 3+).

Exit criterion: "validated records with original source links". Evidence (all commands run
on 2026-12-05):
- 72 of 72 targeted 2025 stewards' decisions persisted, each linked to its fia.com PDF URL,
  with SHA-256, document number, publication time and the local raw copy.
- `verify`: 72 incidents and 574 evidence spans re-checked against the stored PDFs (hash,
  https fia.com URL, span text at page/offset, fact/decision text = span). 0 problems.
- Outcome and penalty extraction for all 71 decisions with a recognised outcome was
  compared by hand with the decision wording: no mismatches found.
- Idempotence: a second ingest on PostgreSQL reported 72 `unchanged` with no new rows.
- Migrations: upgrade → downgrade → upgrade on PostgreSQL 16; upgrade on SQLite.
- `docker compose up -d --build`: backend container healthy on :8000, serving Postgres data.
- 79 tests pass (`pytest`), `ruff` clean, `mypy` clean.

## 2025 data now in the database
| | count |
|---|---|
| Documents discovered on fia.com (25 event pages) | 1,366 (269 decisions, 156 summons, ...) |
| Target-category decisions fetched and parsed | 72 |
| By category | collision 35, leaving track/advantage 14, impeding 12, forcing off track 10, unsafe rejoin 1 |
| By outcome | penalty 45, no further action 25, warning 2 |
| Review status | pending human approval 70, needs_review 2 |
| Quarantined / fetch failures / access denied | 0 / 0 / 0 |

The 2 `needs_review` records are Hungary Doc 42 (PDF has no Fact line; fact taken from the
FIA listing title) and Saudi Arabia Doc 20 (PDF has no Session line; session left NULL).

## Completed milestones (Sprint 1)
- Repo scaffold, `.env.example`, `docker-compose.yml` (Postgres 16, Qdrant 1.12.4, backend),
  backend Dockerfile, CI workflow (lint, types, tests).
- Schema for all spec §05 entities + `penalties`, `ingest_runs`; migrations 0001, 0002.
- Polite HTTP client (allowlist, robots + Crawl-delay 10 s, retries, cache, stop on denial).
- FIA adapter (HTML discovery), local-file adapter, JSONL manifest, classifiers.
- Deterministic decision parser with evidence spans; validator with quarantine; idempotent
  persistence with supersession; season-scoped other-party resolution.
- CLI: `discover`, `ingest`, `ingest-local`, `review`, `report`, `verify`.
- API: `/api/v1/health`, `/incidents`, `/incidents/{id}`, `/coverage` with request IDs and
  the `{code, message, trace_id}` error envelope.
- Synthetic fixture generator (season 2099, stamped, excluded by default).

## Pending tasks (Sprint 1 follow-ups, non-blocking)
- Human review: approve or reject the 72 records (`review list` / `review approve`). They are
  validated automatically but not yet approved by a person.
- Expand ingestion beyond the target categories and to 2024/2026 (spec: 200+ when available).

## Fix list (found while testing the UI, 2026-12-05; not started)
Deferred by the owner ("not now"). Each needs a test before it is ticked.

/ask answer quality
- [ ] **False-premise questions get a bare "not enough evidence".** Example: "what's the max
  speed of driving virtual safety car". Retrieval found F1SR 56.1/56.3/56.5/56.6 (scores
  0.55-0.59), but the rules set no km/h limit (56.5: stay above a minimum time set by the FIA
  ECU), so Gemini returned `insufficient_evidence`. Fix: SYSTEM_PROMPT rule 6 in
  `app/ask/service.py` should allow answering from what the evidence does say when the
  question assumes something the evidence does not state, and say what is absent.
- [ ] **Model-reported `insufficient_evidence` hides everything.** `_generate` leaves `cited`
  empty, so no sources are returned, and the UI shows `missing_information` only under claims.
  Fix: return the retrieved evidence as uncited "retrieved sources" in that case and show the
  model's missing-information note in the "Not enough evidence" banner (`frontend/app/page.tsx`).

Question routing (`app/ask/router.py`)
- [ ] **Misspelled event names are not matched** ("signapore grand prix" -> no event filter).
  Fix: fuzzy match against DB event names (only when one event is clearly closest).
- [ ] **First names are not matched** ("Lando and Oscar" -> no driver filter; only full names
  and unique surnames work). Fix: unique first names / aliases from `driver_aliases`, never
  guessed when ambiguous.

User messages
- [ ] **"Not enough evidence" does not say why.** It should state the indexed coverage (2025
  season only) and that the stewards may not have issued any decision about the incident.
  Examples: "2024 Abu Dhabi GP controversy" (2024 not ingested; router filtered to season
  2024, 0 hits, no model call); "Lando and Oscar contact in Singapore" (the FIA's 61
  Singapore 2025 documents include no summons or decision about it).

Scope and deployment (owner decisions)
- [ ] Other seasons (2024, 2021) are not ingested; Phase 1 spec is 2025 only. Media
  "controversy" is out of scope by design (FIA documents only).
- [ ] Before public hosting: per-visitor rate limiting, production `ALLOWED_ORIGINS`, HTTPS,
  rebuild the Docker image with the embeddings extra and BGE-M3 (current image predates /ask),
  host with >= 4 GB RAM, protect admin endpoints.
- [ ] Preload BGE-M3 at API startup so the first question does not wait 60-90 s.

## Known issues and limitations
- Runs on localhost only; nothing is deployed yet (phases 4-5: Neon, Render, Vercel).
- The compose `backend` service now builds the slim production image (no embedding model):
  it needs `VECTOR_STORE=sql` or the qdrant service, and browser query vectors
  (`QUERY_EMBEDDING=client`). For local BGE-M3 work use the venv API.
- /ask latency is high: ~30 s per Gemini call even with low thinking, plus ~15 s to load
  BGE-M3 on the first query in a process. Not yet measured systematically.
- The dense relevance floor (0.5) and the 4+4 evidence split are set by inspection, not
  tuned. Citation validation checks that ids exist and numbers appear in the cited text;
  it cannot prove a claim is fully supported (human-reviewed sample is Sprint 3+).
- The Docker backend image has no embedding model, so /ask there returns 503
  `index_unavailable`. Run the API from the local venv until the image includes it.
- `thinkingConfig.thinkingLevel` for generateContent is inferred from Google's thinking docs
  (which show the Interactions API form) and confirmed only by a live call being accepted.
- Dense search alone ranks some unrelated regulation text closely (e.g. "change of
  direction" also returns car-count articles at ~0.5). BM25, reranking and a labelled
  evaluation set are Sprint 3.
- Embeddings need the optional `[embeddings]` extra (torch CPU + sentence-transformers) and
  the BGE-M3 weights (~2.3 GB, Hugging Face cache). The Docker backend image does not include
  them yet, so query embedding currently runs only from the local venv.
- First model download: Hugging Face's Xet transfer failed here; `HF_HUB_DISABLE_XET=1`
  worked. transformers also auto-downloaded a converted model.safetensors copy (2.27 GB,
  unused); the embedder now sets `DISABLE_SAFETENSORS_CONVERSION=true`.
- Token counts for chunk sizing are estimates (words + punctuation), not model tokens.
- Regulation effective dates are unverified: fia.com lists publication dates only. Links are
  `candidate` (latest issue published on/before the decision), not confirmed applicability.
- The only 2025 Appendix L on fia.com was published 10 Dec 2025, after nearly all 2025
  incidents (`candidate_later`). Earlier 2025 versions are not listed, so the text in force
  at the time of each incident is not verified. Answers must say so.
- Only Appendix L Chapter IV is parsed; the ISC body (e.g. Art. 12.2.1) is not ingested.
- F1SR lettered items (a), b)) are kept inside their sub-article, not separate rows.
- Listing dates have no time; regulation `published_at` is midnight UTC of the listed date.
- Re-parsing decisions recreates incident rows, so incident IDs change after a
  `PARSER_VERSION` bump (no record had been approved yet, so no review was lost).
- `decisions.outcome` is decision-level: if the competitor is fined and the driver is only
  warned, the outcome is `penalty`. Per-recipient detail is in `penalties.recipient`. Sprint 4
  statistics must count by recipient.
- Other-party cars mentioned only in the Reason (not the Fact) are not recorded as
  participants. 3 other-party participants have no resolved driver.
- Rule references are stored as raw text and normalised paths (`ISC:AppL.IV.2(d)`,
  `F1SR:37.5`) with `resolution_status='unresolved'` until regulations are ingested.
- Publication times are stored in UTC from fia.com's "CET" label (fixed +01:00, raw string
  kept). Whether summer times were really CEST is unverified.
- Recall/correction notices are classified (`recall_notice`) but not yet linked to the
  decisions they withdraw. Supersession works only for new bytes at the same URL.
- `events.round` is NULL (not published on the FIA document pages).

## Environment notes
- Docker Desktop 4.101.0 installed 2026-12-05. In Git Bash, `docker` is not on PATH: use
  PowerShell, or prepend `C:\Program Files\Docker\Docker\resources\bin` (the credential
  helper must be on PATH for builds).
- `.env` now points `DATABASE_URL` at the compose Postgres. A SQLite copy of the same data
  remains in `data/processed/racecontrol.db`.

## LLM provider notes (docs checked 2026-12-05)
- Neither provider publishes fixed free-tier numbers in its docs (Gemini: AI Studio shows
  them per project; Groq: the table's plan label is ambiguous). Local caps default to
  conservative values; adjust them in `.env` to your account's limits.
- Gemini's free tier may use prompts to improve Google's products. Fine for public FIA
  text; matters for user-entered incident descriptions (Sprint 4 assessment mode).
- Gemini deprecations: gemini-4-argon redirects to the paid gemini-4-carbon from
  2026-12-15. Not used here, and blocked by the free-tier allowlist.

## Next implementation steps (Sprint 2: Vertical slice)
1. ~~Regulation acquisition, article parser, link resolution~~ done.
2. ~~Chunking, embeddings, Qdrant dense retrieval~~ done.
3. ~~LLM adapter, citation validation, `POST /api/v1/ask`~~ done.
4. ~~Minimal Next.js UI~~ done. Sprint 2 exit criterion met.
5. Next: decide deployment; then Sprint 3 (BM25 + reranking, evaluation set, Playwright).
