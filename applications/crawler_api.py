"""FastAPI app and route handlers for the News Retriever service.

Run with:
    uv run uvicorn applications.crawler_api:app --reload --port 8000

Then open http://localhost:8000/docs for interactive API docs.

This module is intentionally thin: request/response models live in
``schemas``, business logic in ``services``, and the routes below just wrap the
service calls in a threadpool and translate ``ServiceError`` into HTTP errors.
"""

import os
import sys

# Allow running this file directly (python applications/crawler_api.py) by
# putting the project root on sys.path so the `applications` and
# `core_components` packages are importable.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from applications import services
from applications.config import STATIC_DIR
from applications.schemas import (
    AskRequest,
    CollectRequest,
    CollectResponse,
    DigestRequest,
)

app = FastAPI(
    title="News Retriever API",
    description="Collect news from NewsAPI and search them with hybrid keyword + semantic search.",
    version="0.1.0",
)


@app.get("/")
def root():
    """Serve the single-page web UI."""
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/collect/newsapi", response_model=CollectResponse)
async def collect_newsapi(req: CollectRequest = CollectRequest()):
    """Fetch Bloomberg articles from NewsAPI and index them into Elasticsearch.

    If ``from_date`` is omitted, the ``LAST_DAY_RETRIEVED`` cursor from config.txt
    is used; on success the cursor is advanced with a 1-day overlap.
    """
    try:
        return await run_in_threadpool(services.collect_bloomberg, req.from_date)
    except services.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@app.get("/search")
async def search(
    q: str,
    k: int = 10,
    days: int | None = None,
    sentiment: str | None = None,
    topic: list[str] | None = Query(default=None),
    include_duplicates: bool = False,
):
    """Hybrid keyword + semantic search over indexed articles.

    - ``q``: query text
    - ``k``: max number of results
    - ``days``: if set, only match articles published in the last N days
    - ``sentiment``: filter to one of ``positive``/``negative``/``neutral``
    - ``topic``: repeatable; match articles tagged with ANY given topic
    - ``include_duplicates``: keep near-duplicate articles (hidden by default)
    """
    return await run_in_threadpool(
        services.search_articles, q, k, days, sentiment, topic, include_duplicates
    )


@app.get("/topics")
async def topics():
    """List available enriched topics with counts (for the search facet)."""
    return await run_in_threadpool(services.topic_facets)


@app.get("/clusters")
async def clusters(days: int = 1):
    """Group the last N days of articles into near-duplicate story clusters."""
    return await run_in_threadpool(services.story_clusters, days)


@app.post("/ask")
async def ask(req: AskRequest):
    """Answer a question over the indexed articles (retrieval-augmented generation)."""
    try:
        return await run_in_threadpool(services.rag_answer, req.question, req.k, req.days)
    except services.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@app.post("/digest")
async def digest(req: DigestRequest = DigestRequest()):
    """Summarize the last N days of indexed articles into a themed briefing."""
    try:
        return await run_in_threadpool(services.build_digest, req.days)
    except services.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("applications.crawler_api:app", host="0.0.0.0", port=8000)
