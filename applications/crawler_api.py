"""FastAPI service for collecting and searching news articles in Elasticsearch.

Run with:
    uv run uvicorn applications.crawler_api:app --reload --port 8000

Then open http://localhost:8000/docs for interactive API docs.
"""

import os
import sys
from datetime import datetime, timedelta

# Allow running this file directly (python applications/crawler_api.py) by
# putting the project root on sys.path so `core_components` is importable.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import anthropic

from core_components.data_collector_core import DataCollector
from core_components.data_collector_db import DataCollectorDB

load_dotenv(override=True)

ES_URL = os.environ.get("ES_URL", "http://localhost:9200")
NEWS_API_KEY = os.environ.get("NEWS_API_KEY", "")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.txt")
NO_LOWER_BOUND = "0000-00-00"
ANSWER_MODEL = "anthropic.claude-sonnet-5"

# Claude is reached through Apple's internal gateway, authenticated with a
# short-lived appleconnect OAuth token rather than an API key.
ANTHROPIC_BASE_URL = os.environ.get(
    "ANTHROPIC_BASE_URL", "https://floodgate.g.apple.com/api/anthropic"
)
APPLECONNECT_TOKEN_CMD = (
    "/usr/local/bin/appleconnect getToken "
    "-C hvys3fcwcteqrvw3qzkvtk86viuoqv --token-type=oauth "
    "--interactivity-type=none -E prod -G pkce "
    "-o openid,dsid,accountname,profile,groups"
)


def _anthropic_client() -> anthropic.Anthropic:
    """Build an Anthropic client authenticated via an appleconnect OAuth token.

    Tokens are short-lived, so a fresh one is fetched per call.
    """
    auth_token = os.popen(APPLECONNECT_TOKEN_CMD).read().split()[-1]
    return anthropic.Anthropic(auth_token=auth_token, base_url=ANTHROPIC_BASE_URL)

app = FastAPI(
    title="News Retriever API",
    description="Collect news from NewsAPI and search them with hybrid keyword + semantic search.",
    version="0.1.0",
)

# Instantiate the store once; it ensures the index exists on construction.
db = DataCollectorDB(ES_URL)


class CollectRequest(BaseModel):
    from_date: str | None = Field(
        default=None,
        description="ISO date to collect articles from. If omitted, the "
        "LAST_DAY_RETRIEVED value from config.txt is used.",
    )


class CollectResponse(BaseModel):
    sources: int
    collected: int
    indexed: int
    failed: int
    from_date: str
    last_day_retrieved: str


# NewsAPI source IDs to collect from.
SOURCE_IDS = ["bloomberg"]


def get_last_retrieved_day() -> str:
    """Read LAST_DAY_RETRIEVED from config.txt, or NO_LOWER_BOUND if absent."""
    if not os.path.exists(CONFIG_PATH):
        return NO_LOWER_BOUND
    with open(CONFIG_PATH) as f:
        for line in f:
            if line.startswith("LAST_DAY_RETRIEVED"):
                return line.strip().split("=", 1)[1]
    return NO_LOWER_BOUND


def set_last_retrieved_day(value: str) -> None:
    """Write LAST_DAY_RETRIEVED=<value> to config.txt, updating in place."""
    lines = []
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            lines = f.readlines()

    for i, line in enumerate(lines):
        if line.startswith("LAST_DAY_RETRIEVED"):
            lines[i] = f"LAST_DAY_RETRIEVED={value}\n"
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"LAST_DAY_RETRIEVED={value}\n")

    with open(CONFIG_PATH, "w") as f:
        f.writelines(lines)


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

    Retrieves articles from the ``bloomberg`` source published since
    ``from_date`` and bulk-indexes them. If ``from_date`` is omitted, the
    ``LAST_DAY_RETRIEVED`` cursor from config.txt is used. On success the cursor
    is advanced to the current time. Network calls are blocking, so they run in
    a threadpool.
    """
    if not NEWS_API_KEY:
        raise HTTPException(status_code=500, detail="NEWS_API_KEY is not set.")

    from_date = req.from_date or get_last_retrieved_day()

    collector = DataCollector(api_key=NEWS_API_KEY)

    status, articles = await run_in_threadpool(
        collector.retrieve_data, from_date, SOURCE_IDS
    )
    if status != "ok":
        raise HTTPException(status_code=502, detail="Failed to retrieve NewsAPI articles.")

    indexed, failed = await run_in_threadpool(db.save_articles, articles)

    # Advance the cursor to one day ago, giving the next collect a 1-day overlap
    # so late-published articles aren't missed. Idempotent indexing (url as _id)
    # keeps the overlap from creating duplicates.
    last_day = (datetime.now() - timedelta(days=1)).isoformat()
    set_last_retrieved_day(last_day)

    return CollectResponse(
        sources=len(SOURCE_IDS),
        collected=len(articles),
        indexed=indexed,
        failed=failed,
        from_date=from_date,
        last_day_retrieved=last_day,
    )


@app.get("/search")
async def search(
    q: str,
    k: int = 10,
    days: int | None = None,
):
    """Hybrid keyword + semantic search over indexed articles.

    - ``q``: query text
    - ``k``: max number of results
    - ``days``: if set, only match articles published in the last N days
    """
    hits = await run_in_threadpool(db.hybrid_search, q, k, days)
    results = [{"score": h.get("_score"), **h["_source"]} for h in hits]
    return {"count": len(results), "results": results}


class AskRequest(BaseModel):
    question: str = Field(..., description="Natural-language question about the news.")
    k: int = Field(default=5, ge=1, le=20, description="How many articles to retrieve as context.")
    days: int | None = Field(default=None, description="Only use articles from the last N days.")


def _rag_answer(question: str, k: int, days: int | None):
    """Retrieve relevant articles, then ask Claude to answer grounded in them."""
    hits = db.hybrid_search(question, k, days)

    context_parts = []
    sources = []
    for i, hit in enumerate(hits, 1):
        src = hit["_source"]
        title = src.get("title") or "(untitled)"
        body = src.get("content") or src.get("description") or ""
        url = src.get("url") or ""
        context_parts.append(f"[{i}] {title}\n{body}\nURL: {url}")
        sources.append({
            "n": i,
            "title": title,
            "url": url,
            "source_name": src.get("source_name"),
            "publishedAt": src.get("publishedAt"),
        })

    if not context_parts:
        return "No indexed articles matched this question. Try collecting more news first.", []

    context = "\n\n".join(context_parts)
    system = (
        "You are a news research assistant. Answer the user's question using ONLY "
        "the numbered articles provided. Cite the articles you use inline with their "
        "number in square brackets, e.g. [1], [2]. If the articles don't contain "
        "enough information to answer, say so plainly rather than guessing."
    )

    client = _anthropic_client()
    message = client.messages.create(
        model=ANSWER_MODEL,
        max_tokens=1024,
        system=system,
        messages=[{
            "role": "user",
            "content": f"Articles:\n\n{context}\n\nQuestion: {question}",
        }],
    )
    answer = "".join(b.text for b in message.content if b.type == "text")
    return answer, sources


@app.post("/ask")
async def ask(req: AskRequest):
    """Answer a question over the indexed articles (retrieval-augmented generation).

    Retrieves the top-k relevant articles via ``hybrid_search`` and has Claude
    answer grounded in them, with inline citations. Network/model calls are
    blocking, so they run in a threadpool.
    """
    try:
        answer, sources = await run_in_threadpool(
            _rag_answer, req.question, req.k, req.days
        )
    except (anthropic.APIError, IndexError, OSError) as e:
        raise HTTPException(status_code=502, detail=f"Claude request failed: {e}")

    return {"answer": answer, "sources": sources}


class DigestRequest(BaseModel):
    days: int = Field(default=1, ge=1, le=30, description="Summarize articles from the last N days.")


# Cap how many recent articles are fed to the model for a digest.
MAX_DIGEST_ARTICLES = 40


def _build_digest(days: int):
    """Summarize the last N days of articles into a themed briefing via Claude."""
    hits = db.search_article_last_n_days(days)
    truncated = len(hits) > MAX_DIGEST_ARTICLES
    hits = hits[:MAX_DIGEST_ARTICLES]

    context_parts = []
    sources = []
    for i, hit in enumerate(hits, 1):
        src = hit["_source"]
        title = src.get("title") or "(untitled)"
        body = src.get("description") or src.get("content") or ""
        url = src.get("url") or ""
        context_parts.append(f"[{i}] {title}\n{body}\nURL: {url}")
        sources.append({
            "n": i,
            "title": title,
            "url": url,
            "source_name": src.get("source_name"),
            "publishedAt": src.get("publishedAt"),
        })

    if not context_parts:
        return f"No articles found in the last {days} day(s). Collect some news first.", [], False

    context = "\n\n".join(context_parts)
    system = (
        "You are a news editor producing a concise daily briefing. Group the "
        "provided numbered articles into themed sections (e.g. Markets, Tech, "
        "Macro, World, Other — only include sections that have articles). Under "
        "each section, write short bullet points summarizing the key stories, and "
        "end every bullet with the citation number(s) in square brackets, e.g. [3]. "
        "Use ONLY the provided articles; do not invent facts. Format as Markdown "
        "with '## ' section headers and '- ' bullets."
    )

    client = _anthropic_client()
    message = client.messages.create(
        model=ANSWER_MODEL,
        max_tokens=2048,
        system=system,
        messages=[{
            "role": "user",
            "content": f"Articles from the last {days} day(s):\n\n{context}\n\n"
                       "Write the briefing.",
        }],
    )
    digest = "".join(b.text for b in message.content if b.type == "text")
    return digest, sources, truncated


@app.post("/digest")
async def digest(req: DigestRequest = DigestRequest()):
    """Summarize the last N days of indexed articles into a themed briefing.

    Pulls recent articles via ``search_article_last_n_days`` and has Claude group
    them into themed sections with cited bullet points. Returns ``{digest,
    sources, count, truncated}``.
    """
    try:
        text, sources, truncated = await run_in_threadpool(_build_digest, req.days)
    except (anthropic.APIError, IndexError, OSError) as e:
        raise HTTPException(status_code=502, detail=f"Claude request failed: {e}")

    return {
        "digest": text,
        "sources": sources,
        "count": len(sources),
        "truncated": truncated,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("applications.crawler_api:app", host="0.0.0.0", port=8000)
    # collector = DataCollector(api_key=NEWS_API_KEY)
    # status, source_ids = collector.get_list_of_sources(None, language='en', country='us')                                                                                                             
                                                                                                                                                                  
    # if status == "error":                                                                                                                                           
    #     raise HTTPException(status_code=502, detail="Failed to fetch NewsAPI sources.")  
    # print(source_ids)
    # ['abc-news', 'al-jazeera-english', 'ars-technica', 'associated-press', 'axios', 'bleacher-report', 'bloomberg', 'breitbart-news', 'business-insider', 'buzzfeed', 'cbs-news', 'cnn', 'crypto-coins-news', 'engadget', 'espn', 'espn-cric-info', 'fortune', 'fox-news', 'fox-sports', 'google-news', 'hacker-news', 'ign', 'mashable', 'medical-news-today', 'msnbc', 'mtv-news', 'national-geographic', 'national-review', 'nbc-news', 'new-scientist', 'newsweek', 'new-york-magazine', 'next-big-future', 'nfl-news', 'nhl-news', 'politico', 'polygon', 'recode', 'reddit-r-all', 'techcrunch', 'techradar', 'the-american-conservative', 'the-hill', 'the-huffington-post', 'the-next-web', 'the-verge', 'the-wall-street-journal', 'the-washington-post', 'the-washington-times', 'time', 'usa-today', 'vice-news', 'wired']