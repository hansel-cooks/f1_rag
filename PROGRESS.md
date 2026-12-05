# PROGRESS

_Last updated: 2026-12-05 (Sprint 2 in progress)_

## Current sprint
**Sprint 2, Vertical slice: in progress.** Sprint 1 passed its exit gate (details below).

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
- [ ] Minimal Next.js UI (question box, answer with validated citations, source links).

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

## Known issues and limitations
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
3. Embedding provider interface (BGE-M3) + Qdrant collection; dense retrieval.
4. ~~LLM adapter~~ done; still to do: citation validation against evidence spans.
5. `POST /api/v1/ask` and a minimal Next.js UI. Exit: one real sourced question answered
   end to end.
