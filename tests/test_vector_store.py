from __future__ import annotations

import pytest

from src.config import Settings
from src.vector_store import _parse_vector_dimension, build_vector_store


def _make_settings(tmp_path) -> Settings:
    return Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://bizrag:pw@localhost:5432/bizrag",
        vector_table_name="document_chunks",
        chunk_size=1000,
        chunk_overlap=150,
        retrieval_top_k=5,
        max_upload_mb=25,
        documents_dir=tmp_path,
    )


def test_parse_vector_dimension() -> None:
    assert _parse_vector_dimension("vector(768)") == 768
    assert _parse_vector_dimension("vector(3072)") == 3072
    assert _parse_vector_dimension("text") is None
    assert _parse_vector_dimension(None) is None


def test_build_vector_store_skips_init_when_table_exists(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    settings = _make_settings(tmp_path)
    init_called = []

    class FakeEngine:
        def init_vectorstore_table(self, **kwargs):
            init_called.append(kwargs)

    fake_store = object()

    monkeypatch.setattr("src.vector_store.ensure_pgvector_extension", lambda s: None)
    monkeypatch.setattr(
        "src.vector_store.inspect_vector_table",
        lambda s: {
            "exists": True,
            "vector_dimension": 768,
            "columns": {"source", "document_id", "file_type", "page", "chunk_index", "start_index"},
        },
    )
    monkeypatch.setattr("src.vector_store.PGEngine.from_connection_string", lambda url: FakeEngine())
    monkeypatch.setattr("src.vector_store.PGVectorStore.create_sync", lambda **kwargs: fake_store)

    store = build_vector_store(settings, verify_embeddings=False)
    assert store is fake_store
    assert init_called == []


def test_build_vector_store_raises_on_dimension_mismatch(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    settings = _make_settings(tmp_path)

    monkeypatch.setattr("src.vector_store.ensure_pgvector_extension", lambda s: None)
    monkeypatch.setattr(
        "src.vector_store.inspect_vector_table",
        lambda s: {
            "exists": True,
            "vector_dimension": 3072,
            "columns": {"source", "document_id", "file_type", "page", "chunk_index", "start_index"},
        },
    )
    monkeypatch.setattr("src.vector_store.PGEngine.from_connection_string", lambda url: object())

    with pytest.raises(RuntimeError, match="Vector dimension mismatch"):
        build_vector_store(settings, verify_embeddings=False)
