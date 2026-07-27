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

    def save_articles(self, articles):
        if not articles:
            return 0, 0

        texts = [
            f"{a.get('title', '')}\n{a.get('description', '') or ''}".strip()
            for a in articles
        ]
        vectors = _Embedder.encode(texts)

        actions = []
        for article, vec in zip(articles, vectors):
            article["source_id"] = article["source"]["id"]
            article["source_name"] = article["source"]["name"]
            del article["source"]
            article["embedding"] = vec
            action = {
                "_index": self.ARTICLE_INDEX,
                "_source": article,
            }
            # Use the article URL as the document id so re-collecting the same
            # article (e.g. within the cursor's overlap window) updates it in
            # place instead of creating a duplicate.
            if article.get("url"):
                action["_id"] = article["url"]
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

    def hybrid_search(self, query_text: str, k: int = 10, days: int | None = None):
        """Hybrid keyword + semantic search.

        Combines a BM25 match on title/description with a kNN search over
        the embedding vector. Optionally restricts to the last `days` days.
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

        if days is not None:
            date_filter = {"range": {"publishedAt": {"gte": f"now-{days}d"}}}
            bool_query["bool"]["filter"] = [date_filter]
            knn["filter"] = date_filter

        response = self.es.search(
            index=self.ARTICLE_INDEX,
            query=bool_query,
            knn=knn,
            size=k,
            source_excludes=["embedding"],
        )
        return response["hits"]["hits"]
