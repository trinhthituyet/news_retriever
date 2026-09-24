"""Article store on Elasticsearch with hybrid keyword + vector search.

Embeddings are produced by a local sentence-transformers model (free, no API).
The default model `all-MiniLM-L6-v2` produces 384-dim vectors and is small
enough to run on a laptop CPU.
"""

from elasticsearch import Elasticsearch
from elasticsearch.helpers import bulk

EMBEDDING_MODEL = "all-MiniLM-L6-v2"
EMBEDDING_DIM = 384


class _Embedder:
    """Lazy singleton — loads the model on first use so importing this module
    doesn't pull torch into memory until embeddings are actually needed."""
    _model = None

    @classmethod
    def encode(cls, texts: list[str]) -> list[list[float]]:
        if cls._model is None:
            from sentence_transformers import SentenceTransformer
            cls._model = SentenceTransformer(EMBEDDING_MODEL)
        vectors = cls._model.encode(texts, normalize_embeddings=True)
        return vectors.tolist()


class DataCollectorDB:
    ARTICLE_INDEX = "articles-index"
    # Cosine similarity at/above which a new article is flagged as a duplicate
    # of an existing one at index time. Conservative (higher than the digest's
    # clustering threshold) so search only hides true near-duplicates.
    DUP_COSINE_THRESHOLD = 0.9

    def __init__(self, urls):
        self.es = Elasticsearch(urls)
        self._ensure_index()

    def _ensure_index(self):
        mappings = {
            "properties": {
                "source_id": {"type": "keyword"},
                "source_name": {"type": "keyword"},
                "author": {"type": "text"},
                "title": {"type": "text"},
                "description": {"type": "text"},
                "url": {"type": "keyword"},
                "urlToImage": {"type": "keyword"},
                "publishedAt": {"type": "date"},
                "content": {"type": "text"},
                # LLM-enriched fields (added at index time by an optional
                # enricher; see save_articles). Keyword fields support faceted
                # filtering and aggregations.
                "summary": {"type": "text"},
                "topics": {"type": "keyword"},
                "entities": {"type": "keyword"},
                "sentiment": {"type": "keyword"},
                # If set, the url of the canonical article this one duplicates
                # (near-identical embedding). Lets search hide duplicates.
                "duplicate_of": {"type": "keyword"},
                "embedding": {
                    "type": "dense_vector",
                    "dims": EMBEDDING_DIM,
                    "index": True,
                    "similarity": "cosine",
                },
            }
        }
        if self.es.indices.exists(index=self.ARTICLE_INDEX):
            self.es.indices.put_mapping(
                index=self.ARTICLE_INDEX,
                properties=mappings["properties"],
            )
        else:
            self.es.indices.create(index=self.ARTICLE_INDEX, mappings=mappings)

    def _nearest_existing_url(self, vector, exclude_url):
        """Return (url, cosine) of the most similar already-indexed article.

        Uses a kNN self-search. ES reports cosine as ``(1 + cos) / 2``; we invert
        that. Returns ``(None, 0.0)`` on empty index or any error (dedup must not
        block indexing).
        """
        knn = {"field": "embedding", "query_vector": vector, "k": 1, "num_candidates": 50}
        if exclude_url:
            knn["filter"] = {"bool": {"must_not": [{"term": {"url": exclude_url}}]}}
        try:
            resp = self.es.search(
                index=self.ARTICLE_INDEX, knn=knn, size=1, source_includes=["url"]
            )
        except Exception:
            return None, 0.0
        hits = resp["hits"]["hits"]
        if not hits:
            return None, 0.0
        cosine = 2 * hits[0]["_score"] - 1
        return hits[0]["_source"].get("url"), cosine

    def save_articles(self, articles, enricher=None, dedup=True):
        """Bulk-index NewsAPI articles, optionally enriched and deduped at index time.

        ``enricher`` is an optional callable ``list[article] -> list[dict]``
        returning one enrichment dict per article (aligned by index) with any of
        ``summary``, ``topics``, ``entities``, ``sentiment``. Enrichment failures
        must be non-fatal — the callable should return empty dicts, and indexing
        proceeds either way.

        When ``dedup`` is true, each article's embedding is compared (cosine) to
        earlier articles in this batch and to the existing index; a near-duplicate
        (>= ``DUP_COSINE_THRESHOLD``) gets a ``duplicate_of`` field pointing at the
        canonical article's url, without being dropped.
        """
        if not articles:
            return 0, 0

        enrichments = enricher(articles) if enricher else []

        texts = [
            f"{a.get('title', '')}\n{a.get('description', '') or ''}".strip()
            for a in articles
        ]
        vectors = _Embedder.encode(texts)

        # (vector, url) of non-duplicate articles seen so far this batch, for
        # intra-batch dedup (the index doesn't see them until bulk() runs).
        batch_canonicals = []

        actions = []
        for i, (article, vec) in enumerate(zip(articles, vectors)):
            article["source_id"] = article["source"]["id"]
            article["source_name"] = article["source"]["name"]
            del article["source"]
            article["embedding"] = vec

            enrich = enrichments[i] if i < len(enrichments) else None
            if enrich:
                for field in ("summary", "topics", "entities", "sentiment"):
                    value = enrich.get(field)
                    if value:
                        article[field] = value

            url = article.get("url")
            if dedup:
                dup_of = None
                # Intra-batch: match an earlier canonical article.
                for cvec, curl in batch_canonicals:
                    cosine = sum(a * b for a, b in zip(cvec, vec))
                    if cosine >= self.DUP_COSINE_THRESHOLD:
                        dup_of = curl
                        break
                # Cross-run: match something already in the index.
                if dup_of is None:
                    near_url, cosine = self._nearest_existing_url(vec, url)
                    if near_url and cosine >= self.DUP_COSINE_THRESHOLD:
                        dup_of = near_url

                if dup_of:
                    article["duplicate_of"] = dup_of
                else:
                    batch_canonicals.append((vec, url))

            action = {
                "_index": self.ARTICLE_INDEX,
                "_source": article,
            }
            # Use the article URL as the document id so re-collecting the same
            # article (e.g. within the cursor's overlap window) updates it in
            # place instead of creating a duplicate.
            if url:
                action["_id"] = url
            actions.append(action)

        success, failed = bulk(self.es, actions)
        print("success: ", success)
        print("fail: ", failed)
        return success, len(failed) if isinstance(failed, list) else failed

    def search_article_title(self, search_text):
        response = self.es.search(
            index=self.ARTICLE_INDEX,
            query={"match": {"title": search_text}},
            size=10000,
            source_excludes=["embedding"],
        )
        return response["hits"]["hits"]

    def search_article_last_n_days(self, n):
        response = self.es.search(
            index=self.ARTICLE_INDEX,
            query={"range": {"publishedAt": {"gte": f"now-{n}d", "lte": "now"}}},
            size=10000,
            source_excludes=["embedding"],
        )
        return response["hits"]["hits"]

    def search_recent_with_embeddings(self, n, size=200):
        """Recent articles from the last `n` days, **including** their embedding.

        Used for semantic clustering, which needs the vectors (unlike the other
        search methods, which exclude them for payload size).
        """
        response = self.es.search(
            index=self.ARTICLE_INDEX,
            query={"range": {"publishedAt": {"gte": f"now-{n}d", "lte": "now"}}},
            size=size,
        )
        return response["hits"]["hits"]

    def hybrid_search(
        self,
        query_text: str,
        k: int = 10,
        days: int | None = None,
        sentiment: str | None = None,
        topics: list[str] | None = None,
        include_duplicates: bool = False,
    ):
        """Hybrid keyword + semantic search.

        Combines a BM25 match on title/description with a kNN search over
        the embedding vector. Optional filters (applied to both the keyword and
        vector legs): `days` (recency), `sentiment`, and `topics` (any match).
        By default, articles flagged as near-duplicates (`duplicate_of` set) are
        excluded; pass `include_duplicates=True` to keep them.
        """
        query_vector = _Embedder.encode([query_text])[0]

        knn = {
            "field": "embedding",
            "query_vector": query_vector,
            "k": k,
            "num_candidates": max(100, k * 10),
        }
        bool_query = {
            "bool": {
                "should": [
                    {"match": {"title": {"query": query_text, "boost": 2.0}}},
                    {"match": {"description": query_text}},
                ]
            }
        }

        filters = []
        if days is not None:
            filters.append({"range": {"publishedAt": {"gte": f"now-{days}d"}}})
        if sentiment:
            filters.append({"term": {"sentiment": sentiment}})
        if topics:
            # Match articles tagged with ANY of the requested topics.
            filters.append({"terms": {"topics": topics}})
        if not include_duplicates:
            filters.append({"bool": {"must_not": {"exists": {"field": "duplicate_of"}}}})

        if filters:
            bool_query["bool"]["filter"] = filters
            knn["filter"] = filters

        response = self.es.search(
            index=self.ARTICLE_INDEX,
            query=bool_query,
            knn=knn,
            size=k,
            source_excludes=["embedding"],
        )
        return response["hits"]["hits"]

    def list_topics(self, size: int = 50):
        """Return the most common enriched topics as ``[{topic, count}]``.

        Backed by a terms aggregation over the ``topics`` keyword field, so it
        reflects whatever the enricher has tagged across the index.
        """
        response = self.es.search(
            index=self.ARTICLE_INDEX,
            size=0,
            aggs={"topics": {"terms": {"field": "topics", "size": size}}},
        )
        buckets = response["aggregations"]["topics"]["buckets"]
        return [{"topic": b["key"], "count": b["doc_count"]} for b in buckets]
