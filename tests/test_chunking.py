from __future__ import annotations

from langchain_core.documents import Document

from src.chunking import split_documents
from src.config import Settings


def _make_settings(tmp_path, chunk_size: int = 100, chunk_overlap: int = 25) -> Settings:
    return Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://user:pass@localhost:5432/db",
        vector_table_name="document_chunks",
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        retrieval_top_k=5,
        max_upload_mb=25,
        documents_dir=tmp_path,
    )


def test_split_documents_preserves_metadata_and_overlap(tmp_path) -> None:
    settings = _make_settings(tmp_path, chunk_size=100, chunk_overlap=25)
    long_text = " ".join(f"word{i:03d}" for i in range(40))
    source_doc = Document(
        page_content=long_text,
        metadata={
            "source": "annual_report.pdf",
            "file_type": "pdf",
            "page": 4,
            "document_id": "sha256-test",
        },
    )

    chunks = split_documents([source_doc], settings)
    assert len(chunks) >= 3

    for idx, chunk in enumerate(chunks):
        assert chunk.metadata["source"] == "annual_report.pdf"
        assert chunk.metadata["file_type"] == "pdf"
        assert chunk.metadata["page"] == 4
        assert chunk.metadata["document_id"] == "sha256-test"
        assert chunk.metadata["chunk_index"] == idx
        assert isinstance(chunk.metadata["start_index"], int)

    # Verify adjacent chunks actually share overlapping text.
    first_tail = chunks[0].page_content[-25:]
    assert any(word in chunks[1].page_content for word in first_tail.split())


def test_split_documents_empty_input_returns_empty_list(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    assert split_documents([], settings) == []
