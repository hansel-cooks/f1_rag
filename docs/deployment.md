# Deployment

Target, all on free plans: the page on **Vercel**, the API on **Render** (Docker web service),
data and vectors in **Neon** Postgres. Nothing paid is enabled. The server holds no LLM keys:
users bring their own (`LLM_BYOK=required`), and questions are embedded in the browser.

Status (2026-12-06): live. Page https://f1-rag.vercel.app, API
https://racecontrol-api.onrender.com (Render Blueprint `race_Agent`, region Singapore), data in
Neon (Singapore). Code: github.com/hansel-cooks/f1_rag, branch `main` (local branch `deploy`).

```
browser ──(page, model runtime)──> Vercel   (Next.js static page, CSP, /ort/ runtime)
   │ ──(model files)─────────────> huggingface.co (pinned revision, cached in the browser)
   └──(/api/v1, query vector, user key)──> Render  (FastAPI, slim image) ──> Neon Postgres
                                              └──(user key, per request)──> chosen LLM provider
```

## API (Render)

- Blueprint: [render.yaml](../render.yaml). Free web service, `healthCheckPath: /api/v1/health`,
  deploys only after CI passes (`autoDeployTrigger: checksPass`).
- Image: [backend/Dockerfile](../backend/Dockerfile). python:3.12-slim, no torch, user 10001,
  listens on `$PORT`, runs `alembic upgrade head` at start (the free plan has no pre-deploy
  step), one worker (512 MB).
- Plain settings: [backend/.env.production.example](../backend/.env.production.example), the
  same values as in render.yaml (tests/test_config.py checks this).
- Secrets, entered in the Render dashboard only (`sync: false`):
  - `DATABASE_URL`: the Neon connection string (`postgres://` is accepted; psycopg 3 is used).
  - `ALLOWED_ORIGINS`: the exact page origin, e.g. `https://<project>.vercel.app`. `*` is refused.
  - `ADMIN_TOKEN` (optional): enables `GET /api/v1/llm/usage` with header `x-admin-token`.
- Protection in the app (`app/api/protect.py`): per-IP limits (ask 6/min and 60/h, model
  list 10/min, others 120/min), all users together 60 asks/min, 64 KiB bodies, 4 concurrent
  asks, security headers. The client IP comes from `CLIENT_IP_HEADER=cf-connecting-ip`:
  Cloudflare sits in front of Render, sets that header and answers 403 to client-supplied
  copies. Measured on the live service (2026-12-06): the last `X-Forwarded-For` entry is
  client-controlled on Render (12 requests with different fake values were never limited), so
  `TRUSTED_PROXY_HOPS=1` is only the fallback when the header is missing.
- Free-plan behaviour: the service sleeps after 15 minutes idle; the first request then takes
  about a minute. The first question after a start also loads the vector matrix (a few
  seconds). Paid instances do not sleep; not enabled (owner approval needed).

## Page (Vercel)

- Project root: `frontend/`. Build: `npm run build` (its `prebuild` copies the ONNX runtime
  into `public/ort/`).
- Environment: `NEXT_PUBLIC_API_BASE=https://<render-service>.onrender.com` (also sets the
  CSP `connect-src`), `NEXT_TELEMETRY_DISABLED=1`.
- Headers from [frontend/next.config.ts](../frontend/next.config.ts): CSP (scripts only from
  the site, `wasm-unsafe-eval`, connections to the API and Hugging Face only, no framing),
  nosniff, DENY, no-referrer, COOP, Permissions-Policy, HSTS. `script-src` keeps
  `'unsafe-inline'` for Next's inline bootstrap; the page renders no user-supplied HTML.

## Data (Neon), phase 4

Done 2026-12-06. Project in AWS ap-southeast-1 (Singapore), PostgreSQL 18, database `neondb`.
The connection string is kept only in the git-ignored `.env` as `NEON_DATABASE_URL` (local
work keeps using `DATABASE_URL`) and goes into Render as `DATABASE_URL`. Use the `-pooler`
host for the app; use the direct host (without `-pooler`) for `pg_dump`/`pg_restore`.

How it was copied (repeatable):
1. Local backup: `pg_dump -Fc` of the local database to `data/backups/` (git-ignored), with
   its SHA-256 noted in PROGRESS.md.
2. `pg_restore --no-owner --no-privileges --single-transaction --exit-on-error` into the empty
   Neon database, using a restore list that skips the *data* of `llm_calls` and `ask_traces`
   (local test activity; the tables themselves are created). Run from the local Postgres
   container so no Postgres client is needed on Windows.
3. Checked: `alembic current` = 0006 (head); for each of the 20 tables the row count and an
   MD5 over all rows match the local database (except the two skipped tables, empty on Neon);
   health shows 1954 vectors / 1954 chunks; the 54 eval questions return identical top-10
   hits and scores from Neon and local; the page answered from Neon.

Latency: one `/ask` runs about 100-240 SQL statements (lazy loading). From a far-away machine
(~390 ms per round trip) a sources-only answer takes ~50 s; the API must run in the same
region as Neon (render.yaml: `singapore`), where a round trip is a few milliseconds.

To refresh Neon after a local re-ingest, repeat steps 1-3 into an emptied database (or
restore into a new Neon branch and switch the URL), then re-check counts.

## Rollback

- API: Render keeps previous deploys; roll back to the last good one in the dashboard.
  Migrations so far only add tables and columns, so an older image still runs on the newer
  schema; check this again before rolling back past a migration that changes or drops data.
- Page: promote the previous Vercel deployment.
- Retrieval: the BGE-M3 collection stays in local Qdrant (`QUERY_EMBEDDING=server`,
  `VECTOR_STORE=qdrant`) for local use; production stays on bge-small.

## CI

[.github/workflows/ci.yml](../.github/workflows/ci.yml): backend lint, types and tests; the
production image is built and checked to run as non-root; frontend type check and build.
The workflow token is read-only and nothing is published.
