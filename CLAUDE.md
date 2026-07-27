# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

News Retriever ingests news articles from NewsAPI and indexes them into
Elasticsearch for hybrid keyword + semantic search. Python 3.12, managed with `uv`.

## Commands

```bash
# Install deps into .venv
uv sync

# Start Elasticsearch (single-node, security disabled, on :9200)
docker compose up -d

# Run the FastAPI search service; docs at http://localhost:8000/docs
uv run uvicorn applications.crawler_api:app --reload --port 8000

# Run the NewsAPI collector once (needs NEWS_API_KEY in .env)
uv run python applications/data_collector_app.py
```

There is no test suite, linter config, or CI in this repo.

## Configuration

- `.env` (gitignored): `NEWS_API_KEY` (newsapi.org), optionally `ES_URL` (default `http://localhost:9200`) and `ANTHROPIC_BASE_URL` (default is Apple's internal gateway).
- `config.txt`: single-line `LAST_DAY_RETRIEVED=<iso-datetime>` cursor, read/written by the NewsAPI collector to fetch only new articles. A value of `0000-00-00` means "no cursor yet" and drops the `from_param` filter.

## Architecture

**Ingestion** happens two ways, both backed by `DataCollector` (`core_components/data_collector_core.py`), which pulls source IDs then paginates newsapi.org's `/everything` endpoint:

- **CLI** (`applications/data_collector_app.py`): `DataCollectorApp.collect_data()` orchestrates a run and advances the `config.txt` cursor.
- **API** (`applications/crawler_api.py`): `POST /collect/newsapi` triggers collection restricted to the `bloomberg` source (`SOURCE_IDS`). Body has an optional `from_date`; if omitted it falls back to the `LAST_DAY_RETRIEVED` cursor in `config.txt`, and on success the cursor is advanced to `now - 1 day` (a 1-day overlap so late-published articles aren't missed).

Both index into the Elasticsearch `articles-index` (defined in `core_components/data_collector_db.py`) via `DataCollectorDB.save_articles()`, which flattens the nested `source` dict into `source_id`/`source_name`, uses the article `url` as the `_id` (idempotent — the cursor overlap won't create duplicates), and returns `(indexed, failed)` counts.

**Search** (`applications/crawler_api.py`): `GET /search?q=...&k=...&days=...` over `DataCollectorDB.hybrid_search()`, plus `GET /health`.

**RAG Q&A** (`applications/crawler_api.py`): `POST /ask` — retrieves the top-k articles via `hybrid_search()` and has Claude (`ANSWER_MODEL`, via the `anthropic` SDK) answer grounded in them with inline citations. Returns `{answer, sources}`.

**Daily digest** (`applications/crawler_api.py`): `POST /digest {days}` — pulls recent articles via `search_article_last_n_days()` (capped at `MAX_DIGEST_ARTICLES`) and has Claude group them into themed Markdown sections with cited bullets. Returns `{digest, sources, count, truncated}`.

Both LLM endpoints build the Anthropic client via `llm.anthropic_client()`, which fetches a short-lived OAuth token from the `appleconnect` CLI and points the SDK at Apple's internal gateway (`ANTHROPIC_BASE_URL`) — no `ANTHROPIC_API_KEY` is used.

**Web UI**: `GET /` serves `applications/static/index.html` — a single-page vanilla-JS front end with Collect, Search, Ask, and Digest panels that call the same-origin API.

### `applications/` package layout

The API is split into thin, single-responsibility modules:
- `config.py` — env vars, paths, and tunable constants (`SOURCE_IDS`, `ANSWER_MODEL`, `MAX_DIGEST_ARTICLES`, gateway URL/token command).
- `llm.py` — `anthropic_client()` (appleconnect token + gateway base URL).
- `cursor.py` — `config.txt` read/write for the `LAST_DAY_RETRIEVED` cursor.
- `schemas.py` — Pydantic request/response models.
- `services.py` — all business logic (`collect_bloomberg`, `search_articles`, `rag_answer`, `build_digest`), the shared `db` instance, and `ServiceError`. Functions are sync and HTTP-agnostic.
- `crawler_api.py` — FastAPI `app` and thin route handlers that wrap services in a threadpool and translate `ServiceError` → `HTTPException`. Still the uvicorn entry point (`applications.crawler_api:app`).

### Search & embeddings

`DataCollectorDB` provides `hybrid_search()` combining a BM25 match on title/description with kNN over a `dense_vector` embedding field. Embeddings come from a **local** `sentence-transformers` model (`all-MiniLM-L6-v2`, 384-dim, cosine) — no external embedding API. The model is a lazy singleton (`_Embedder`) so importing the module doesn't load torch until embeddings are needed. `_ensure_index()` runs on `DataCollectorDB` construction and creates/updates the mapping.

## Known issues / gotchas

- The CLI (`data_collector_app.py`) collects from *all* NewsAPI sources (not just `bloomberg`) and manages its own `config.txt` cursor with a `now - 1 day` timestamp. It shares `save_articles()`, so it's idempotent too. The API path (`crawler_api.py`) is the maintained one.
