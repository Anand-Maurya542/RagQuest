from __future__ import annotations

import hashlib
import io
import uuid
from pathlib import Path

import pymupdf
from docx import Document as DocxDocument
from langchain_core.documents import Document

from src.chunking import split_documents
from src.config import Settings
from src.models import IndexedFileResult

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}


def validate_file_input(file_name: str, file_bytes: bytes, max_bytes: int | None = None) -> tuple[str, str]:
    """Sanitize filename to basename and validate extension, non-emptiness, and size."""
    clean_name = Path(file_name).name
    if not clean_name:
        raise ValueError("File name cannot be empty.")

    suffix = Path(clean_name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{suffix or 'none'}'. Supported formats: PDF, DOCX, TXT, MD."
        )
    if not file_bytes:
        raise ValueError(f"'{clean_name}' is empty (0 bytes).")
    if max_bytes is not None and len(file_bytes) > max_bytes:
        size_mb = len(file_bytes) / (1024 * 1024)
        limit_mb = max_bytes / (1024 * 1024)
        raise ValueError(
            f"'{clean_name}' ({size_mb:.1f} MB) exceeds the {limit_mb:.0f} MB upload limit."
        )
    return clean_name, suffix


def extract_documents(
    file_name: str,
    file_bytes: bytes,
    max_bytes: int | None = None,
) -> tuple[list[Document], list[str], str]:
    """Extract text into LangChain Documents, preserving source and 1-based PDF pages.

    Returns (documents, warnings, document_id).
    """
    clean_name, suffix = validate_file_input(file_name, file_bytes, max_bytes=max_bytes)
    document_id = hashlib.sha256(file_bytes).hexdigest()
    documents: list[Document] = []
    warnings: list[str] = []

    if suffix == ".pdf":
        with pymupdf.open(stream=file_bytes, filetype="pdf") as pdf:
            for page_number, page in enumerate(pdf, start=1):
                text = page.get_text("text").strip()
                if not text:
                    continue
                documents.append(
                    Document(
                        page_content=text,
                        metadata={
                            "source": clean_name,
                            "file_type": "pdf",
                            "page": page_number,
                            "document_id": document_id,
                        },
                    )
                )
        if not documents:
            warnings.append(
                f"{clean_name}: no selectable text found. It may be a scanned PDF; "
                "OCR is not included in Milestone 1."
            )

    elif suffix == ".docx":
        docx = DocxDocument(io.BytesIO(file_bytes))
        parts = [p.text.strip() for p in docx.paragraphs if p.text.strip()]
        for table in docx.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        text = "\n".join(parts).strip()
        if text:
            documents.append(
                Document(
                    page_content=text,
                    metadata={
                        "source": clean_name,
                        "file_type": "docx",
                        # DOCX layout is reflowable and lacks stable PDF-style page numbers.
                        "page": None,
                        "document_id": document_id,
                    },
                )
            )

    else:  # .txt or .md
        try:
            text = file_bytes.decode("utf-8-sig").strip()
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"'{clean_name}' is not valid UTF-8 text. Convert the file to UTF-8 and retry."
            ) from exc
        if text:
            documents.append(
                Document(
                    page_content=text,
                    metadata={
                        "source": clean_name,
                        "file_type": suffix.lstrip("."),
                        "page": None,
                        "document_id": document_id,
                    },
                )
            )

    if not documents and not warnings:
        raise ValueError(f"No readable text was extracted from '{clean_name}'.")
    return documents, warnings, document_id


def make_chunk_ids(document_id: str, chunk_count: int) -> list[str]:
    """Generate deterministic UUIDv5 IDs per (document_id, chunk_index)."""
    return [
        str(uuid.uuid5(uuid.NAMESPACE_URL, f"{document_id}:{idx}"))
        for idx in range(chunk_count)
    ]


def index_file_bytes(
    file_name: str,
    file_bytes: bytes,
    vector_store,
    settings: Settings,
    existing_doc_id: str | None = None,
    delete_by_source_fn=None,
) -> IndexedFileResult:
    """Extract, chunk, and idempotently index file bytes into the vector store."""
    clean_name, _ = validate_file_input(
        file_name,
        file_bytes,
        max_bytes=settings.max_upload_bytes,
    )
    document_id = hashlib.sha256(file_bytes).hexdigest()

    if existing_doc_id == document_id:
        return IndexedFileResult(
            source=clean_name,
            document_id=document_id,
            status="skipped_unchanged",
            chunk_count=0,
            warnings=[f"{clean_name}: unchanged content already indexed; skipped duplicate indexing."],
        )

    source_documents, warnings, _ = extract_documents(
        clean_name,
        file_bytes,
        max_bytes=settings.max_upload_bytes,
    )
    if not source_documents:
        return IndexedFileResult(
            source=clean_name,
            document_id=document_id,
            status="skipped_empty",
            chunk_count=0,
            warnings=warnings,
        )

    chunks = split_documents(source_documents, settings)
    replaced = False
    if existing_doc_id is not None and existing_doc_id != document_id:
        if delete_by_source_fn is not None:
            delete_by_source_fn(clean_name)
        else:
            vector_store.delete(filter={"source": clean_name})
        replaced = True
        warnings.append(
            f"{clean_name}: file content changed; replaced previously indexed chunks for this source."
        )

    chunk_ids = make_chunk_ids(document_id, len(chunks))
    vector_store.add_documents(chunks, ids=chunk_ids)

    return IndexedFileResult(
        source=clean_name,
        document_id=document_id,
        status="replaced" if replaced else "indexed",
        chunk_count=len(chunks),
        warnings=warnings,
    )
