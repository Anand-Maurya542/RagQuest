from __future__ import annotations

import io
import uuid

import pymupdf
import pytest
from docx import Document as DocxDocument

from src.config import Settings
from src.ingestion import extract_documents, index_file_bytes, make_chunk_ids


def _make_settings(tmp_path) -> Settings:
    return Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://user:pass@localhost:5432/db",
        vector_table_name="document_chunks",
        chunk_size=120,
        chunk_overlap=30,
        retrieval_top_k=5,
        max_upload_mb=1,
        documents_dir=tmp_path,
    )


def _make_pdf_bytes(pages: list[str]) -> bytes:
    pdf = pymupdf.open()
    for content in pages:
        page = pdf.new_page()
        if content:
            page.insert_text((72, 72), content)
    return pdf.tobytes()


def _make_docx_bytes(paragraphs: list[str], rows: list[list[str]] | None = None) -> bytes:
    doc = DocxDocument()
    for para in paragraphs:
        doc.add_paragraph(para)
    if rows:
        table = doc.add_table(rows=len(rows), cols=len(rows[0]))
        for r_idx, row in enumerate(rows):
            for c_idx, val in enumerate(row):
                table.cell(r_idx, c_idx).text = val
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class FakeVectorStore:
    def __init__(self) -> None:
        self.added: list[tuple[list, list[str]]] = []
        self.deleted_filters: list[dict] = []

    def add_documents(self, documents, ids=None):
        self.added.append((documents, ids or []))
        return ids or []

    def delete(self, ids=None, filter=None):
        if filter is not None:
            self.deleted_filters.append(filter)
        return True


def test_pdf_extraction_preserves_one_based_pages(tmp_path) -> None:
    pdf_bytes = _make_pdf_bytes(["Revenue rose 14% in Q1.", "", "Operating margin reached 18%."])
    docs, warnings, doc_id = extract_documents("folder/q1_report.pdf", pdf_bytes)

    assert warnings == []
    assert len(doc_id) == 64
    assert len(docs) == 2
    assert docs[0].metadata["source"] == "q1_report.pdf"
    assert docs[0].metadata["file_type"] == "pdf"
    assert docs[0].metadata["page"] == 1
    assert docs[1].metadata["page"] == 3
    assert "Operating margin" in docs[1].page_content


def test_scanned_pdf_warns_without_indexing(tmp_path) -> None:
    pdf_bytes = _make_pdf_bytes(["", "   "])
    docs, warnings, _ = extract_documents("scanned.pdf", pdf_bytes)

    assert docs == []
    assert len(warnings) == 1
    assert "OCR is not included" in warnings[0]


def test_docx_extracts_paragraphs_and_tables_with_no_page(tmp_path) -> None:
    docx_bytes = _make_docx_bytes(
        ["Executive Summary: Store traffic grew."],
        rows=[["Region", "Growth"], ["North", "+12%"]],
    )
    docs, warnings, _ = extract_documents("summary.docx", docx_bytes)

    assert warnings == []
    assert len(docs) == 1
    assert docs[0].metadata["file_type"] == "docx"
    assert docs[0].metadata["page"] is None
    assert "Executive Summary" in docs[0].page_content
    assert "Region | Growth" in docs[0].page_content
    assert "North | +12%" in docs[0].page_content


def test_txt_and_md_utf8_validation_and_rejection() -> None:
    docs, warnings, _ = extract_documents("notes.md", "\ufeff# Margin Analysis\nGross margin improved.".encode("utf-8"))
    assert warnings == []
    assert docs[0].metadata["file_type"] == "md"
    assert docs[0].page_content.startswith("# Margin Analysis")

    with pytest.raises(ValueError, match="not valid UTF-8"):
        extract_documents("bad.txt", b"\xff\xfe\x00\x80")

    with pytest.raises(ValueError, match="No readable text"):
        extract_documents("blank.txt", b"   \n\t  ")


def test_extension_size_and_empty_validation() -> None:
    with pytest.raises(ValueError, match="Unsupported file type"):
        extract_documents("sales.csv", b"a,b\n1,2\n")

    with pytest.raises(ValueError, match="empty"):
        extract_documents("empty.txt", b"")

    with pytest.raises(ValueError, match="upload limit"):
        extract_documents("big.txt", b"x" * 2048, max_bytes=1024)


def test_idempotent_indexing_skips_unchanged_and_replaces_changed(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    store = FakeVectorStore()
    payload_v1 = b"Quarterly revenue increased due to higher enterprise renewals."

    first = index_file_bytes("report.txt", payload_v1, store, settings)
    assert first.status == "indexed"
    assert first.chunk_count == 1
    assert len(store.added) == 1
    assert uuid.UUID(store.added[0][1][0])  # valid UUIDv5

    # Unchanged re-upload must skip without calling add_documents again.
    second = index_file_bytes(
        "report.txt",
        payload_v1,
        store,
        settings,
        existing_doc_id=first.document_id,
    )
    assert second.status == "skipped_unchanged"
    assert second.chunk_count == 0
    assert len(store.added) == 1

    # Changed file with same source replaces only that source.
    payload_v2 = b"Updated quarterly revenue declined slightly in Q2."
    third = index_file_bytes(
        "report.txt",
        payload_v2,
        store,
        settings,
        existing_doc_id=first.document_id,
    )
    assert third.status == "replaced"
    assert third.chunk_count == 1
    assert store.deleted_filters == [{"source": "report.txt"}]
    assert len(store.added) == 2


def test_make_chunk_ids_deterministic() -> None:
    ids_a = make_chunk_ids("abc", 3)
    ids_b = make_chunk_ids("abc", 3)
    assert ids_a == ids_b
    assert len(set(ids_a)) == 3
