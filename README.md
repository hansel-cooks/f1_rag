# RaceControl AI

Ask questions about Formula 1 rules and stewards' decisions, and get answers where every
sentence cites a source the server has checked.

**Live:** https://f1-rag.vercel.app (the example questions open saved answers right away; to
ask your own, connect a free Groq or Gemini key, which is never stored).

![The page answering why Yuki Tsunoda was penalised in Qatar: a cited answer, the checked sources, and comparable decisions with their outcomes](docs/img/screenshot.png)

> RaceControl AI is not an official FIA service, not a steward and not a substitute for the
> original decision documents. It has no affiliation with the FIA or Formula 1.

## The problem

F1 penalties are decided by stewards and published as PDFs on fia.com, next to regulations
that change several times a season. Answering "why was he penalised, and which rule was it?"
means finding the right decision, the article it cites, and the version of the rules
published at the time. General chatbots answer confidently and cite nothing you can check.

## How it works

```mermaid
flowchart LR
  subgraph Offline["Offline (CLI)"]
    FIA["fia.com HTML + PDFs<br/>robots.txt, 10 s crawl delay"] --> Parse["Deterministic parser<br/>page/offset spans per field"]
    Parse --> DB[("Postgres<br/>decisions, articles, versions")]
    DB --> Chunk["Chunker + bge-small<br/>embeddings"] --> DB
  end
  subgraph Browser["Browser (Vercel)"]
    Q["Question + earlier questions"] --> Emb["bge-small in a Web Worker<br/>(WebGPU / WASM)"]
  end
  Emb -->|"question vector"| Router
  subgraph API["API (Render, FastAPI)"]
    Router["Router: season, event, driver,<br/>misspellings, follow-ups"] --> Search["Hybrid search<br/>BM25 + dense, weighted RRF"]
    Search --> LLM["User's LLM key<br/>JSON claims E1..En"]
    LLM --> Check["Citation validation<br/>ids, coverage, numbers"]
  end
  DB --- Search
  Check -->|"answer, or sources only"| Out["Answer with checked citations"]
```

1. **Ingestion** discovers documents from fia.com's HTML (never guessed URLs), respects the
   site's crawl delay and stops on any bot challenge, and parses each decision into fields
   that each point to a page and character offset in the PDF.
2. **Retrieval** runs keyword (BM25) and vector search, merged by weighted rank fusion. The
   question is first read for an event, driver and season (venues, nicknames, car numbers,
   misspellings), and follow-ups inherit them from earlier questions.
3. **Answering**: the language model must return claims that each cite evidence ids. The
   server checks every citation (the id exists, each claim is cited, every number appears
   in the cited text), retries once, and otherwise returns the sources without an answer.

## Results

| | |
|---|---|
| Corpus | 72 stewards' decisions from 23 events of 2025; 6 regulation issues, 2,006 articles and sub-articles; 1,954 search chunks |
| Retrieval (54 labelled questions) | recall@5 **0.963**, recall@10 1.0, MRR@10 0.880 (hybrid) |
| Reworded questions (misspellings, venues, abbreviations) | article recall@5 0.50 -> **0.75** with question understanding |
| Follow-ups (14 labelled conversations) | recall@5 0.50 alone -> **1.0** with history |
| Tests | 253 backend (offline, synthetic fixtures) + 24 browser tests, all in CI |
| Hosting cost | $0: Vercel, Render free, Neon free; users bring their own LLM key |

## Trade-offs worth knowing

- **Deterministic parser, not an LLM, for ingestion.** The FIA decision layout is labelled
  and stable, so a parser gives exact provenance and no invented fields; records it cannot
  read go to a review queue instead of the database.
- **Search model in the browser.** Running bge-small (34 MB, q8) in the visitor's browser
  keeps the API small enough for a free host with no GPU or PyTorch. It costs a little
  recall against BGE-M3 (recall@5 0.944 vs 0.981 dense), which hybrid search wins back
  (0.963).
- **Vectors in a plain Postgres table, exact cosine in numpy.** At about 2,000 chunks this is
  faster to run and cheaper than a hosted vector database; Qdrant stays for local work.
- **No answer rather than an unchecked one.** If citations fail validation twice, the user
  gets the sources only. Warnings (unverified effective dates, unreviewed records) come from
  metadata, never from the model.
- **Bring your own key, no LiteLLM.** Small httpx adapters for five providers; keys live in
  tab memory only and are never stored or logged. LiteLLM was left out after its 2026
  supply-chain compromises.
- **Tried and dropped:** plain RRF (k=60) lowered recall@5 to 0.907 and was replaced by a
  tuned weighting; a reverse abbreviation expansion cost one labelled question its top-5
  place and was removed.

## What works now

- Discovery of FIA Formula One event documents from fia.com HTML into a JSONL manifest.
- Fetching under robots.txt rules (fia.com's 10-second crawl delay), with caching,
  limited retries, and a full stop on access denial or bot challenges.
- Deterministic parsing of stewards' decisions, with page/offset evidence spans for every
  field, plus validation, a quarantine for bad records, and idempotent persistence.
- A review CLI and a read-only API: `/api/v1/health`, `/incidents`, `/incidents/{id}`,
  `/coverage`. OpenAPI docs are at `/docs`.
- `POST /api/v1/ask`: answers from regulations and decisions with server-validated citations
  (falls back to sources only), and a Next.js page in `frontend/` with follow-up questions,
  New chat, saved chats (kept in the browser only) and comparable past decisions.
- Question embeddings computed in the browser (see "Search model" below), so the
  production API needs no PyTorch.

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
The image is the slim production image (no embedding model), so it expects question vectors
from the page (`QUERY_EMBEDDING=client`). Hosting is described in
[docs/deployment.md](docs/deployment.md).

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

## Your own LLM key (BYOK)

The page has a "Model provider" panel: choose Google Gemini, Groq, OpenAI (GPT), Anthropic
(Claude) or OpenRouter, paste your API key and press Connect. The server checks the key by
fetching the provider's model list (no tokens used) and shows the models that can return
structured answers. The key then goes with each question to this server, which passes it to
that provider's fixed endpoint and discards it: it is not stored, logged or put in a URL,
and the page keeps it only in the tab's memory (gone on reload, Disconnect, or after 30
minutes without a question). You are responsible for usage and charges on your provider
account; on Gemini's free tier Google may use prompts to improve its products.

`LLM_BYOK` controls this: `off` (server keys only), `optional` (default for local work: a user
key if sent, otherwise the server's configured providers) or `required` (production: user
keys only, never the server's; without a key `/ask` returns the matching sources only).
The adapters are plain httpx (`app/llm/openai_compat.py`, `anthropic.py`, `gemini.py`,
`groq.py`); LiteLLM is deliberately not used.

## Search model (browser embeddings)

The index model is `BAAI/bge-small-en-v1.5` (384 dims, CLS pooling, normalised, query prefix
"Represent this sentence for searching relevant passages: "). The page runs the same model
with Transformers.js in a Web Worker (`frontend/lib/embed.worker.ts`): WebGPU with fp16
weights when available, otherwise WebAssembly on the CPU with q8 weights (about 34 MB,
downloaded once from Hugging Face at a pinned revision and cached by the browser). Add
`?cpu=1` to the page URL to force the CPU path. The settings live in
`frontend/lib/embedding.json`; a test checks they match `backend/.env.production.example`.

`/ask` takes `query_embedding: {model, vector}` and treats it as untrusted: the model id must
match the index, and the vector must have the index dimension, finite values and unit length
(`app/retrieval/query_vector.py`). `QUERY_EMBEDDING=client|server|either` selects the mode;
production uses `client` with `EMBEDDING_PROVIDER=none`. The BGE-M3 collection is kept for
rollback (set `EMBEDDING_MODEL=BAAI/bge-m3`, `QUERY_EMBEDDING=server`).

Retrieval quality on 54 labelled questions (`data/eval/retrieval_2025.jsonl`,
`python -m app.retrieval.cli eval`):

| Model | recall@1 | recall@4 | recall@5 | MRR@10 | articles recall@4 |
|---|---|---|---|---|---|
| BGE-M3 (server) | 0.870 | 0.981 | 0.981 | 0.924 | 0.967 |
| bge-small (server / browser fp16) | 0.815 | 0.926 | 0.944 | 0.868 | 0.867 |
| bge-small (browser q8, CPU) | | 0.907 | 0.944 | 0.862 | 0.833 |

Decisions score 1.0 at recall@4 for every model; the loss is in article ranking, so `/ask`
takes 5 articles (recall@5 0.9) and 4 decisions. Cosine scores are model-specific: set
`DENSE_MIN_SCORE=0.64` for bge-small (every labelled correct hit scores at least 0.666;
off-topic probes at most 0.63). Unset, the floor is 0.5, which suits BGE-M3.

### Hybrid search (BM25 + dense)

`RETRIEVAL_MODE=hybrid` (production) adds BM25 keyword search over the chunk text and merges
it with the dense list by weighted Reciprocal Rank Fusion (k=10, BM25 weight 0.7, tuned on
the labelled set). Exact article references still come first, and filters (season, event,
driver, publication date) apply to both lists. Measured with bge-small:

| Mode | recall@1 | recall@5 | recall@10 | MRR@10 |
|---|---|---|---|---|
| dense | 0.815 | 0.944 | 1.000 | 0.868 |
| hybrid (plain RRF, k=60) | 0.852 | 0.907 | 0.981 | 0.884 |
| hybrid (tuned) | 0.833 | 0.963 | 1.000 | 0.880 |

Compare modes with `python -m app.retrieval.cli eval --mode dense|hybrid`.

### Question understanding

Before searching, the question is read for a season, an event and a driver
(`app/ask/router.py`, `app/ask/names.py`). Events match by name, venue or country
("Silverstone", "Interlagos", "Austria"); drivers by full name, surname, first name,
common nickname ("Hulk"), timing code ("VER") or car number ("car 44", "#81"). Misspellings
are matched with RapidFuzz ("Verstapen", "Monacco") and reported as "Read 'Verstapen' as Max
Verstappen". A name that fits several drivers or events is not guessed: the answer says so
and no filter is applied. Abbreviations are spelled out for searching ("DRS" -> "driver
adjustable bodywork", table `backend/app/ask/acronyms.json`, applied in the browser before
embedding and on the server for keyword search). On a set of 14 reworded questions
(`data/eval/query_understanding_2025.jsonl`, `eval --router`), article recall@5 goes from
0.50 to 0.75 and MRR from 0.41 to 0.78; the main set is unchanged (recall@5 0.963).

### Follow-up questions and chats

The page keeps a chat thread, a New chat button and a list of saved chats. Chats are stored
in your browser only (localStorage); the server keeps no conversations. Each new question is
sent with up to four earlier questions of its chat (never the answers) and a second search
vector for "previous question + this one". The server decides deterministically whether the
question is a follow-up (`app/ask/followup.py`: "and in Austria?", "which rule did he
break?", "what does that rule say?") and then keeps the earlier event, driver and season
unless the question names its own; the answer says what was kept. Articles cited in the
matched decisions are added to the evidence, so "which rule?" finds the article itself. On 14
labelled conversations (`data/eval/followups_2025.jsonl`), recall@5 is 0.50 for the question
alone and 1.0 with its history (`eval --router --set ...`, `--ignore-history` to compare).

### Comparable decisions (precedents)

When an answer cites a stewards' decision, the page lists the five decisions whose facts are
most similar, with how each was decided (`GET /api/v1/incidents/{id}/similar`,
`app/retrieval/precedents.py`). Facts are embedded apart from outcomes, so matching never
looks at the result: two "left the track multiple times" cases can be compared on their
penalties. Ranking is the cosine similarity of the fact text, plus 0.05 for the same incident
type and 0.05 for citing the same article; each component is shown ("94% · same type · same
article ISC AppL.IV.2(c) · same event"). Only active records not rejected in review are used,
and real incidents never match synthetic test records.

### Saved examples and a sleeping server

The free API host stops the server when idle, so the page wakes it on load and says so while
it starts. The example questions open saved answers immediately when no model is connected:
they were produced by the real `/ask` pipeline (`scripts/make_example_answers.py`), their
citations were validated by the server, and the page labels them as saved, with the date and
model. Follow-ups in such a chat are asked live.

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

Browser tests for the chat page (Playwright, desktop and phone sizes) mock the API and the
embedding model, and drive your installed Google Chrome, so nothing is downloaded:

```powershell
cd frontend
npm run test:e2e        # starts or reuses npm run dev on :3000
```

## Documentation

- [docs/architecture.md](docs/architecture.md): modules, data flow, key decisions
- [docs/source_registry.md](docs/source_registry.md): sources, access rules, provenance
- [docs/deployment.md](docs/deployment.md): hosting on Vercel, Render and Neon; rollback
- [CLAUDE.md](CLAUDE.md): working context for coding sessions

## Limitations

- 2025 only, and only the target incident types (collisions, forcing off, leaving the track,
  unsafe rejoin, impeding).
- Regulation effective dates are not published by the FIA, so the version in force at a
  given time is a candidate, never confirmed (the answer says so).
- Decision records are parsed automatically; most are not yet reviewed by a person.
- Citation validation checks that cited text exists and contains the claim's numbers; it
  cannot prove a claim is fully supported by its source.
- Fine-grained facts (overlap, corner phase, contact) are not extracted yet.
- Publication times are stored as printed ("CET"), with the raw string kept.
