"""Hybrid retrieval: vector search + keyword search, fused, then reranked."""

from dataclasses import replace
from typing import Protocol

from ai_gateway.aws.bedrock import RerankedItem
from ai_gateway.config import RetrievalConfig
from ai_gateway.logging_config import get_logger
from ai_gateway.metrics import RETRIEVAL_TOP_SIMILARITY
from ai_gateway.models import SearchResult

logger = get_logger(__name__)

# Standard constant of reciprocal rank fusion; it dampens the weight of top ranks.
RRF_K = 60


class SearchModel(Protocol):
    """The Bedrock operations retrieval needs."""

    @property
    def rerank_enabled(self) -> bool: ...

    def embed(self, text: str) -> list[float]: ...

    def rerank(self, query: str, documents: list[str], top_n: int) -> list[RerankedItem]: ...


class ChunkSearch(Protocol):
    """The vector store operations retrieval needs."""

    def vector_search(self, embedding: list[float], readable_roles: list[str], top_k: int) -> list[SearchResult]: ...

    def keyword_search(
        self, text: str, embedding: list[float], readable_roles: list[str], top_k: int
    ) -> list[SearchResult]: ...


class HybridRetriever:
    """Finds the chunks that best answer a question, among those the roles may read.

    1. Vector search and keyword search each return `candidates` chunks.
    2. Reciprocal rank fusion merges the two lists.
    3. Weak matches are dropped: a chunk must reach min_similarity, or half of it
       when keyword search also found it (exact terms are strong evidence).
    4. The Bedrock reranker orders what is left and keeps top_k. If reranking
       fails, the fused order is used so the request still gets an answer.
    """

    def __init__(self, model: SearchModel, store: ChunkSearch, config: RetrievalConfig) -> None:
        self._model = model
        self._store = store
        self._config = config

    def retrieve(self, query: str, readable_roles: list[str]) -> list[SearchResult]:
        """Return up to top_k relevant chunks, best first; empty when nothing is relevant."""
        embedding = self._model.embed(query)
        vector_results = self._store.vector_search(embedding, readable_roles, self._config.candidates)
        keyword_results = self._store.keyword_search(query, embedding, readable_roles, self._config.candidates)

        fused = self._fuse(vector_results, keyword_results)
        best_similarity = max((result.similarity for result in fused), default=0.0)
        RETRIEVAL_TOP_SIMILARITY.observe(best_similarity)

        relevant = [result for result in fused if self._is_relevant(result)]
        if not relevant:
            return []
        if not self._model.rerank_enabled:
            return relevant[: self._config.top_k]
        return self._rerank(query, relevant)

    def _fuse(self, vector_results: list[SearchResult], keyword_results: list[SearchResult]) -> list[SearchResult]:
        """Merge two ranked lists with reciprocal rank fusion."""
        scores: dict[tuple[str, int], float] = {}
        by_key: dict[tuple[str, int], SearchResult] = {}

        for rank, result in enumerate(vector_results):
            scores[result.key] = scores.get(result.key, 0.0) + 1.0 / (RRF_K + rank + 1)
            by_key[result.key] = result
        for rank, result in enumerate(keyword_results):
            scores[result.key] = scores.get(result.key, 0.0) + 1.0 / (RRF_K + rank + 1)
            # Keep the keyword flag when the chunk was found by both searches.
            by_key[result.key] = replace(by_key.get(result.key, result), keyword_match=True)

        ordered_keys = sorted(scores, key=lambda key: scores[key], reverse=True)
        return [by_key[key] for key in ordered_keys]

    def _is_relevant(self, result: SearchResult) -> bool:
        """Apply the similarity threshold, relaxed for exact keyword matches."""
        if result.similarity >= self._config.min_similarity:
            return True
        return result.keyword_match and result.similarity >= self._config.min_similarity / 2

    def _rerank(self, query: str, results: list[SearchResult]) -> list[SearchResult]:
        """Order results with the reranker and keep top_k."""
        documents = [result.chunk.content for result in results]
        try:
            ranked = self._model.rerank(query, documents, self._config.top_k)
        except Exception as error:  # A reranker outage must not fail the request.
            logger.warning("rerank_failed_using_fused_order", error=str(error))
            return results[: self._config.top_k]
        return [replace(results[item.index], rerank_score=item.score) for item in ranked]
