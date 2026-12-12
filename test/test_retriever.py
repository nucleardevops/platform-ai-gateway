"""Tests for hybrid retrieval: fusion, thresholds and reranking."""

from dataclasses import dataclass

from ai_gateway.config import RetrievalConfig
from ai_gateway.models import Chunk, SearchResult
from ai_gateway.retriever import HybridRetriever
from utils.fakes import FakeBedrock

CONFIG = RetrievalConfig(top_k=2, candidates=10, min_similarity=0.4)


def result(name: str, similarity: float, keyword: bool = False) -> SearchResult:
    chunk = Chunk(name, "git", name, f"https://x/{name}", "", 0, f"{name} text", "h", ["all"])
    return SearchResult(chunk=chunk, similarity=similarity, keyword_match=keyword)


@dataclass
class FakeStore:
    vector: list[SearchResult]
    keyword: list[SearchResult]

    def vector_search(self, embedding: list[float], readable_roles: list[str], top_k: int) -> list[SearchResult]:
        return self.vector

    def keyword_search(
        self, text: str, embedding: list[float], readable_roles: list[str], top_k: int
    ) -> list[SearchResult]:
        return self.keyword


def test_fusion_ranks_chunks_found_by_both_searches_first() -> None:
    store = FakeStore(
        vector=[result("a", 0.9), result("b", 0.8)],
        keyword=[result("b", 0.8, keyword=True), result("c", 0.5, keyword=True)],
    )
    results = HybridRetriever(FakeBedrock(), store, CONFIG).retrieve("q", ["all"])

    assert [r.chunk.source_id for r in results] == ["b", "a"]
    assert results[0].keyword_match is True


def test_keyword_matches_get_a_relaxed_similarity_threshold() -> None:
    store = FakeStore(vector=[result("weak", 0.25)], keyword=[result("ticket", 0.25, keyword=True)])
    results = HybridRetriever(FakeBedrock(), store, CONFIG).retrieve("PLAT-1234", ["all"])
    assert [r.chunk.source_id for r in results] == ["ticket"]


def test_nothing_relevant_returns_empty_list() -> None:
    store = FakeStore(vector=[result("x", 0.1)], keyword=[])
    assert HybridRetriever(FakeBedrock(), store, CONFIG).retrieve("q", ["all"]) == []


def test_reranker_decides_final_order_and_sets_scores() -> None:
    model = FakeBedrock(rerank_enabled=True)
    store = FakeStore(vector=[result("a", 0.9), result("b", 0.8), result("c", 0.7)], keyword=[])

    results = HybridRetriever(model, store, CONFIG).retrieve("q", ["all"])

    assert [r.chunk.source_id for r in results] == ["c", "b"]
    assert results[0].rerank_score == 0.9
    assert len(model.rerank_calls[0]) == 3


def test_reranker_failure_falls_back_to_fused_order() -> None:
    model = FakeBedrock(rerank_enabled=True, rerank_fails=True)
    store = FakeStore(vector=[result("a", 0.9), result("b", 0.8), result("c", 0.7)], keyword=[])
    results = HybridRetriever(model, store, CONFIG).retrieve("q", ["all"])
    assert [r.chunk.source_id for r in results] == ["a", "b"]
