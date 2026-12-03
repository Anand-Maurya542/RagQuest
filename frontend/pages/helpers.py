from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from src.chat_assistant import invalidate_query_cache
from src.config import Settings
from src.ingestion import SUPPORTED_EXTENSIONS, index_file_bytes, validate_file_input
from src.models import IndexedFileResult
from src.vector_store import get_indexed_document_id, get_vector_store


def save_uploaded_to_dir(uploaded_file, target_dir: Path, validate_fn, settings: Settings) -> tuple[Path, bytes]:
    """Validate uploaded bytes and persist safely by sanitized basename."""
    raw = uploaded_file.getvalue()
    clean_name, _ = validate_fn(uploaded_file.name, raw, max_bytes=settings.max_upload_bytes)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / clean_name
    target.write_bytes(raw)
    return target, raw


def get_store_or_error(show_ui_error: bool = True):
    """Initialize PostgreSQL/pgvector store cleanly with user-facing diagnostics on failure."""
    try:
        return get_vector_store()
    except Exception as exc:
        if show_ui_error:
            st.error(f"Could not connect to PostgreSQL/pgvector vector store: {exc}")
            st.info("Verify `docker compose up -d db`, `vector` extension availability, and `EMBEDDING_DIMENSIONS`.")
        return None


def index_uploaded_files(
    uploaded_files: list[Any],
    settings: Settings,
    store: Any | None = None,
    get_doc_id_fn=None,
    index_fn=None,
) -> tuple[list[IndexedFileResult], list[str]]:
    """Persist uploaded files to settings.documents_dir and idempotently index them."""
    if not uploaded_files:
        return [], []
    target_store = store if store is not None else get_store_or_error(show_ui_error=False)
    if target_store is None:
        return [], ["Could not connect to PostgreSQL/pgvector vector store."]

    doc_id_lookup = get_doc_id_fn or get_indexed_document_id
    indexer = index_fn or index_file_bytes
    results: list[IndexedFileResult] = []
    errors: list[str] = []
    for uploaded in uploaded_files:
        try:
            saved_path, raw_bytes = save_uploaded_to_dir(
                uploaded, settings.documents_dir, validate_file_input, settings
            )
            existing_id = doc_id_lookup(saved_path.name, settings)
            res = indexer(
                saved_path.name,
                raw_bytes,
                target_store,
                settings,
                existing_doc_id=existing_id,
            )
            results.append(res)
        except Exception as exc:
            errors.append(f"{getattr(uploaded, 'name', 'upload')}: {exc}")
    if any(r.status in ("indexed", "replaced") for r in results):
        invalidate_query_cache()
    return results, errors


def index_documents_folder(
    settings: Settings,
    store: Any | None = None,
    get_doc_id_fn=None,
    index_fn=None,
) -> tuple[list[IndexedFileResult], list[str]]:
    """Idempotently index supported documents already located in settings.documents_dir."""
    files = (
        sorted(p for p in settings.documents_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS)
        if settings.documents_dir.exists()
        else []
    )
    if not files:
        return [], [f"No supported documents found in `{settings.documents_dir}`."]

    target_store = store if store is not None else get_store_or_error(show_ui_error=False)
    if target_store is None:
        return [], ["Could not connect to PostgreSQL/pgvector vector store."]

    doc_id_lookup = get_doc_id_fn or get_indexed_document_id
    indexer = index_fn or index_file_bytes
    results: list[IndexedFileResult] = []
    errors: list[str] = []
    for path in files:
        try:
            existing_id = doc_id_lookup(path.name, settings)
            res = indexer(
                path.name,
                path.read_bytes(),
                target_store,
                settings,
                existing_doc_id=existing_id,
            )
            results.append(res)
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
    if any(r.status in ("indexed", "replaced") for r in results):
        invalidate_query_cache()
    return results, errors
