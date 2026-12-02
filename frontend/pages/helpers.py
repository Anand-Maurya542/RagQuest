from __future__ import annotations

from pathlib import Path

import streamlit as st

from src.config import Settings
from src.vector_store import get_vector_store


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
