from __future__ import annotations

import math
import re
import time

from langchain_core.embeddings import Embeddings
from langchain_google_genai import GoogleGenerativeAIEmbeddings

_RETRY_DELAY_RE = re.compile(r"retry in (\d+(?:\.\d+)?)s", re.IGNORECASE)


def _extract_retry_seconds(exc: Exception, default_wait: float) -> float:
    match = _RETRY_DELAY_RE.search(str(exc))
    if match:
        return min(max(float(match.group(1)) + 1.0, 2.0), 65.0)
    return default_wait


class GeminiRetrievalEmbeddings(Embeddings):
    """Gemini embeddings using retrieval task types, L2 normalization, and 429 backoff."""

    def __init__(
        self,
        api_key: str,
        model: str,
        dimensions: int,
        embedder_cls=GoogleGenerativeAIEmbeddings,
        sleep_fn=time.sleep,
        max_rate_limit_retries: int = 3,
    ) -> None:
        if dimensions <= 0:
            raise ValueError(f"dimensions must be positive, got {dimensions}.")

        self.model = model
        self.dimensions = dimensions
        self._sleep = sleep_fn
        self._max_retries = max_rate_limit_retries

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

    def _call_with_backoff(self, fn, *args):
        for attempt in range(self._max_retries + 1):
            try:
                return fn(*args)
            except Exception as exc:
                msg = str(exc).lower()
                is_rate_limit = "429" in msg or "resource_exhausted" in msg or "503" in msg
                if not is_rate_limit or attempt >= self._max_retries:
                    raise
                wait_s = _extract_retry_seconds(exc, default_wait=15.0 * (attempt + 1))
                self._sleep(wait_s)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._call_with_backoff(self._document_embedder.embed_documents, texts)
        return [self._normalize(vector) for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        vector = self._call_with_backoff(self._query_embedder.embed_query, text)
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
