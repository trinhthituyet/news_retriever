"""Business logic for collection, search, and LLM features.

Functions here are synchronous and HTTP-agnostic; route handlers wrap them in a
threadpool and translate ``ServiceError`` into HTTP responses. The shared
Elasticsearch store is instantiated once at import time.
"""

from datetime import datetime, timedelta

import anthropic

from core_components.data_collector_core import DataCollector
from core_components.data_collector_db import DataCollectorDB

from applications.config import (
    ANSWER_MODEL,
    ES_URL,
    MAX_DIGEST_ARTICLES,
    NEWS_API_KEY,
    SOURCE_IDS,
)
from applications.cursor import get_last_retrieved_day, set_last_retrieved_day
from applications.llm import anthropic_client

# Instantiate the store once; it ensures the index exists on construction.
db = DataCollectorDB(ES_URL)


class ServiceError(Exception):
    """A failure a route should surface with a specific HTTP status."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _article_context(hits, body_first="content"):
    """Build the numbered LLM context block and the parallel sources list.

    ``body_first`` picks whether ``content`` or ``description`` is preferred for
    the article body (they carry different amounts of text per source).
    """
    context_parts = []
    sources = []
    for i, hit in enumerate(hits, 1):
        src = hit["_source"]
        title = src.get("title") or "(untitled)"
        if body_first == "content":
            body = src.get("content") or src.get("description") or ""
        else:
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
    return context_parts, sources


def _ask_claude(system: str, user: str, max_tokens: int) -> str:
    """Call Claude and return the concatenated text, mapping errors to ServiceError."""
    try:
        client = anthropic_client()
        message = client.messages.create(
            model=ANSWER_MODEL,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
    except (anthropic.APIError, IndexError, OSError) as e:
        raise ServiceError(502, f"Claude request failed: {e}")
    return "".join(b.text for b in message.content if b.type == "text")


def collect_bloomberg(from_date: str | None) -> dict:
    """Fetch Bloomberg articles from NewsAPI, index them, and advance the cursor."""
    if not NEWS_API_KEY:
        raise ServiceError(500, "NEWS_API_KEY is not set.")

    from_date = from_date or get_last_retrieved_day()

    collector = DataCollector(api_key=NEWS_API_KEY)
    status, articles = collector.retrieve_data(from_date, SOURCE_IDS)
    if status != "ok":
        raise ServiceError(502, "Failed to retrieve NewsAPI articles.")

    indexed, failed = db.save_articles(articles)

    # Advance the cursor to one day ago, giving the next collect a 1-day overlap
    # so late-published articles aren't missed. Idempotent indexing (url as _id)
    # keeps the overlap from creating duplicates.
    last_day = (datetime.now() - timedelta(days=1)).isoformat()
    set_last_retrieved_day(last_day)

    return {
        "sources": len(SOURCE_IDS),
        "collected": len(articles),
        "indexed": indexed,
        "failed": failed,
        "from_date": from_date,
        "last_day_retrieved": last_day,
    }


def search_articles(q: str, k: int, days: int | None) -> dict:
    """Hybrid keyword + semantic search over indexed articles."""
    hits = db.hybrid_search(q, k, days)
    results = [{"score": h.get("_score"), **h["_source"]} for h in hits]
    return {"count": len(results), "results": results}


def rag_answer(question: str, k: int, days: int | None) -> dict:
    """Retrieve relevant articles, then ask Claude to answer grounded in them."""
    hits = db.hybrid_search(question, k, days)
    context_parts, sources = _article_context(hits, body_first="content")

    if not context_parts:
        return {
            "answer": "No indexed articles matched this question. "
                      "Try collecting more news first.",
            "sources": [],
        }

    context = "\n\n".join(context_parts)
    system = (
        "You are a news research assistant. Answer the user's question using ONLY "
        "the numbered articles provided. Cite the articles you use inline with their "
        "number in square brackets, e.g. [1], [2]. If the articles don't contain "
        "enough information to answer, say so plainly rather than guessing."
    )
    answer = _ask_claude(system, f"Articles:\n\n{context}\n\nQuestion: {question}", 1024)
    return {"answer": answer, "sources": sources}


def build_digest(days: int) -> dict:
    """Summarize the last N days of articles into a themed briefing via Claude."""
    hits = db.search_article_last_n_days(days)
    truncated = len(hits) > MAX_DIGEST_ARTICLES
    hits = hits[:MAX_DIGEST_ARTICLES]

    context_parts, sources = _article_context(hits, body_first="description")

    if not context_parts:
        return {
            "digest": f"No articles found in the last {days} day(s). "
                      "Collect some news first.",
            "sources": [],
            "count": 0,
            "truncated": False,
        }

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
    user = (
        f"Articles from the last {days} day(s):\n\n{context}\n\nWrite the briefing."
    )
    digest = _ask_claude(system, user, 2048)
    return {
        "digest": digest,
        "sources": sources,
        "count": len(sources),
        "truncated": truncated,
    }
