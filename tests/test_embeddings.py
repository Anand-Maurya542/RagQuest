from __future__ import annotations

import math

import pytest

from src.embeddings import GeminiRetrievalEmbeddings, verify_embedding_dimension


class StubEmbedder:
    created_configs: list[dict] = []

    def __init__(self, **kwargs) -> None:
        StubEmbedder.created_configs.append(kwargs)
        self.task_type = kwargs["task_type"]
        self.dimensions = kwargs["output_dimensionality"]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[3.0, 4.0] + [0.0] * (self.dimensions - 2) for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [0.0, 5.0] + [0.0] * (self.dimensions - 2)


def test_retrieval_task_types_and_l2_normalization() -> None:
    StubEmbedder.created_configs = []
    emb = GeminiRetrievalEmbeddings(
        api_key="test-key",
        model="gemini-embedding-001",
        dimensions=8,
        embedder_cls=StubEmbedder,
    )

    task_types = {cfg["task_type"] for cfg in StubEmbedder.created_configs}
    assert task_types == {"RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"}

    doc_vecs = emb.embed_documents(["hello"])
    assert len(doc_vecs) == 1
    assert len(doc_vecs[0]) == 8
    assert math.isclose(doc_vecs[0][0], 0.6, rel_tol=1e-6)
    assert math.isclose(doc_vecs[0][1], 0.8, rel_tol=1e-6)
    assert math.isclose(sum(x * x for x in doc_vecs[0]), 1.0, rel_tol=1e-6)

    q_vec = emb.embed_query("query")
    assert len(q_vec) == 8
    assert math.isclose(sum(x * x for x in q_vec), 1.0, rel_tol=1e-6)
    assert emb.embed_documents([]) == []


def test_verify_embedding_dimension_checks_mismatch() -> None:
    StubEmbedder.created_configs = []
    emb = GeminiRetrievalEmbeddings(
        api_key="test-key",
        model="gemini-embedding-001",
        dimensions=8,
        embedder_cls=StubEmbedder,
    )
    assert verify_embedding_dimension(emb, 8) == 8

    with pytest.raises(RuntimeError, match="Embedding dimension mismatch"):
        verify_embedding_dimension(emb, 768)


def test_embedding_rate_limit_retries_with_backoff() -> None:
    sleeps: list[float] = []

    class FlakyEmbedder(StubEmbedder):
        attempts = 0

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            FlakyEmbedder.attempts += 1
            if FlakyEmbedder.attempts == 1:
                raise RuntimeError("429 RESOURCE_EXHAUSTED. Please retry in 3.5s.")
            return super().embed_documents(texts)

    emb = GeminiRetrievalEmbeddings(
        api_key="test-key",
        model="gemini-embedding-001",
        dimensions=4,
        embedder_cls=FlakyEmbedder,
        sleep_fn=sleeps.append,
        max_rate_limit_retries=2,
    )
    vecs = emb.embed_documents(["hello"])
    assert len(vecs) == 1
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(4.5)
