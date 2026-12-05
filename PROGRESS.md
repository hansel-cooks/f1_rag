# PROGRESS

_Last updated: 2026-12-05 (end of Sprint 1)_

## Current sprint
**Sprint 1, Foundation: exit gate passed.** Next: Sprint 2, Vertical slice (not started).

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

## Next implementation steps (Sprint 2: Vertical slice)
1. Acquire the 2025 F1 Sporting Regulations issues and ISC Appendix L from fia.com
   regulation pages; record issue/effective dates and their status.
2. Article parser + chunking by article/sub-article; resolve `incident_article_links`.
3. Embedding provider interface (BGE-M3) + Qdrant collection; dense retrieval.
4. LLM adapter interface with a deterministic fake provider and one real provider;
   structured JSON output; citation validation against evidence spans.
5. `POST /api/v1/ask` and a minimal Next.js UI. Exit: one real sourced question answered
   end to end.
