from __future__ import annotations

import math
import os
import re
import threading
import time
from collections import OrderedDict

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
        cache_size: int | None = None,
    ) -> None:
        if dimensions <= 0:
            raise ValueError(f"dimensions must be positive, got {dimensions}.")

        self.model = model
        self.dimensions = dimensions
        self._sleep = sleep_fn
        self._max_retries = max_rate_limit_retries
        if cache_size is None:
            try:
                cache_size = max(0, int(os.getenv("EMBEDDING_CACHE_SIZE", "256")))
            except ValueError:
                cache_size = 256
        self._cache_size = max(0, int(cache_size))
        self._query_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._cache_lock = threading.Lock()
        self._cache_hits = 0
        self._cache_misses = 0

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
        cache_key = text.strip() or text
        if self._cache_size > 0:
            with self._cache_lock:
                cached = self._query_cache.get(cache_key)
                if cached is not None:
                    self._query_cache.move_to_end(cache_key)
                    self._cache_hits += 1
                    return list(cached)

        vector = self._call_with_backoff(self._query_embedder.embed_query, text)
        normalized = self._normalize(vector)
        if self._cache_size > 0:
            with self._cache_lock:
                self._cache_misses += 1
                self._query_cache[cache_key] = list(normalized)
                self._query_cache.move_to_end(cache_key)
                while len(self._query_cache) > self._cache_size:
                    self._query_cache.popitem(last=False)
        return normalized

    def cache_stats(self) -> dict[str, int]:
        """Return query-embedding cache size, hit, and miss counts."""
        with self._cache_lock:
            return {
                "size": len(self._query_cache),
                "max_size": self._cache_size,
                "hits": self._cache_hits,
                "misses": self._cache_misses,
            }

    def clear_cache(self) -> None:
        """Clear cached query embeddings and reset hit/miss counters."""
        with self._cache_lock:
            self._query_cache.clear()
            self._cache_hits = 0
            self._cache_misses = 0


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
