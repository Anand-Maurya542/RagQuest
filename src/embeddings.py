from __future__ import annotations

import math

from langchain_core.embeddings import Embeddings
from langchain_google_genai import GoogleGenerativeAIEmbeddings


class GeminiRetrievalEmbeddings(Embeddings):
    """Gemini embeddings using retrieval-specific task types and L2 normalization."""

    def __init__(
        self,
        api_key: str,
        model: str,
        dimensions: int,
        embedder_cls=GoogleGenerativeAIEmbeddings,
    ) -> None:
        if dimensions <= 0:
            raise ValueError(f"dimensions must be positive, got {dimensions}.")

        self.model = model
        self.dimensions = dimensions

        common = {
            "model": model,
            "google_api_key": api_key,
            "output_dimensionality": dimensions,
        }
        self._document_embedder = embedder_cls(
            **common,
            task_type="RETRIEVAL_DOCUMENT",
        )
        self._query_embedder = embedder_cls(
            **common,
            task_type="RETRIEVAL_QUERY",
        )

    @staticmethod
    def _normalize(vector: list[float]) -> list[float]:
        """L2-normalize embeddings so truncated Matryoshka vectors preserve cosine geometry."""
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            return vector
        return [value / norm for value in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._document_embedder.embed_documents(texts)
        return [self._normalize(vector) for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        vector = self._query_embedder.embed_query(text)
        return self._normalize(vector)


def verify_embedding_dimension(embeddings: Embeddings, expected_dimensions: int) -> int:
    """Run a tiny smoke embed and verify returned vector length matches pgvector schema."""
    probe = embeddings.embed_query("dimension verification probe")
    actual = len(probe)
    if actual != expected_dimensions:
        raise RuntimeError(
            f"Embedding dimension mismatch: configured EMBEDDING_DIMENSIONS={expected_dimensions}, "
            f"but model returned {actual} dimensions. Update EMBEDDING_DIMENSIONS or recreate the "
            "pgvector table before indexing."
        )
    return actual
