# Deployment

Target, all on free plans: the page on **Vercel**, the API on **Render** (Docker web service),
data and vectors in **Neon** Postgres. Nothing paid is enabled. The server holds no LLM keys:
users bring their own (`LLM_BYOK=required`), and questions are embedded in the browser.

Status (2026-12-06): phases 1-3 done locally. Phase 4 (Neon) and phase 5 (Render, Vercel,
end-to-end checks) need the owner's accounts and are not done. Nothing is deployed.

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
  asks, security headers. Client IPs come from `X-Forwarded-For` with `TRUSTED_PROXY_HOPS=1`;
  **verify on the live service** that the last entry is the real client before relying on it.
- Free-plan behaviour: the service sleeps after 15 minutes idle; the first request then takes
  about a minute.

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

Planned steps, not yet run:
1. Back up the local Postgres database (`pg_dump`) before anything else.
2. `alembic upgrade head` against Neon.
3. Copy the tables, then build vectors with `VECTOR_STORE=sql` and the bge-small settings
   (`retrieval.cli build`), or copy `chunk_vectors` from the local database.
4. Verify row counts against local, `retrieval.cli status`, and the 54-question eval
   (expected bge-small recall@5 0.944, MRR 0.868).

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
