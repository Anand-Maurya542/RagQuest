from __future__ import annotations

from pathlib import Path

import streamlit as st

from src.config import get_settings
from src.ingestion import SUPPORTED_EXTENSIONS, index_file_bytes, validate_file_input
from src.models import EvidenceItem
from src.rag import answer_question
from src.vector_store import (
    check_database_health,
    get_index_stats,
    get_indexed_document_id,
    get_vector_store,
)

st.set_page_config(page_title="Business Intelligence RAG", page_icon="🔎", layout="wide")
st.title("🔎 Business Intelligence Assistant — Milestone 1")
st.caption("Document ingestion + Gemini embeddings + PostgreSQL/pgvector + evidence-backed Q&A")

try:
    settings = get_settings()
except Exception as exc:
    st.error(str(exc))
    st.info("Copy .env.example to .env, add GOOGLE_API_KEY (or GEMINI_API_KEY), and restart Streamlit.")
    st.stop()


def _render_evidence_items(sources: list[dict | EvidenceItem], expanded: bool = False) -> None:
    if not sources:
        return
    with st.expander("Evidence retrieved", expanded=expanded):
        for source in sources:
            item = source if isinstance(source, dict) else {
                "label": source.label,
                "source": source.source,
                "file_type": source.file_type,
                "page": source.page,
                "chunk_index": source.chunk_index,
                "score": source.score,
                "content": source.content,
            }
            page_text = (
                f", page {item['page']}"
                if item.get("page") is not None
                else f", {str(item.get('file_type', 'doc')).upper()} (no PDF page)"
            )
            chunk_text = f", chunk {item['chunk_index']}" if item.get("chunk_index") is not None else ""
            score_text = f" · cosine distance: {item['score']:.4f}" if item.get("score") is not None else ""
            st.markdown(f"**[{item['label']}] {item['source']}{page_text}{chunk_text}**{score_text}")
            st.caption(item["content"][:1200])


def save_upload(uploaded_file) -> tuple[Path, bytes]:
    """Save uploaded bytes using a sanitized basename within data/documents/."""
    raw = uploaded_file.getvalue()
    clean_name, _ = validate_file_input(
        uploaded_file.name,
        raw,
        max_bytes=settings.max_upload_bytes,
    )
    target_dir = settings.documents_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / clean_name
    target.write_bytes(raw)
    return target, raw


def get_store_or_error():
    try:
        return get_vector_store()
    except Exception as exc:
        st.error(f"Could not initialize PostgreSQL/pgvector store: {exc}")
        st.info(
            "Verify Docker PostgreSQL is running (`docker compose up -d db`), "
            "the `vector` extension is available, and EMBEDDING_DIMENSIONS matches the table."
        )
        return None


def _display_index_result(result) -> None:
    if result.status == "indexed":
        st.success(f"Indexed {result.source}: {result.chunk_count} chunks")
    elif result.status == "replaced":
        st.success(f"Updated {result.source}: replaced old chunks with {result.chunk_count} new chunks")
    elif result.status == "skipped_unchanged":
        st.info(f"Skipped {result.source}: unchanged file is already indexed")
    else:
        st.warning(f"Skipped {result.source}: no indexable text extracted")
    for warning in result.warnings:
        st.warning(warning)


with st.sidebar:
    st.subheader("System status")
    st.success("Gemini API key configured")
    st.code(settings.chat_model, language="text")
    st.caption(f"Embedding: {settings.embedding_model} ({settings.embedding_dimensions}d)")
    st.caption(f"Chunking: size={settings.chunk_size}, overlap={settings.chunk_overlap} | Top-K={settings.retrieval_top_k}")
    st.caption(f"Upload limit: {settings.max_upload_mb} MB per file")

    try:
        db_health = check_database_health(settings)
        st.success(f"PostgreSQL + pgvector ready ({db_health['document_count']} docs, {db_health['chunk_count']} chunks)")
        if db_health["sources"]:
            with st.expander("Indexed documents"):
                for src in db_health["sources"]:
                    st.caption(f"• {src['source']} ({src['file_type']}, {src['chunk_count']} chunks)")
    except Exception as exc:
        st.error(f"Database unavailable: {exc}")

    st.divider()
    st.markdown("**Supported document formats**")
    st.write("PDF, DOCX, TXT, MD")
    st.caption("CSV/Excel are reserved for Milestone 2. Scanned PDFs require OCR (not in Milestone 1).")


st.header("1. Add and index documents")
uploaded_files = st.file_uploader(
    "Choose competition documents",
    type=["pdf", "docx", "txt", "md"],
    accept_multiple_files=True,
)

col1, col2 = st.columns(2)
with col1:
    index_uploads_clicked = st.button(
        "Save and index uploaded files",
        type="primary",
        disabled=not uploaded_files,
        use_container_width=True,
    )
with col2:
    index_folder_clicked = st.button(
        "Index files already in data/documents",
        use_container_width=True,
    )

if index_uploads_clicked and uploaded_files:
    store = get_store_or_error()
    if store is not None:
        for uploaded in uploaded_files:
            try:
                saved_path, raw_bytes = save_upload(uploaded)
                with st.spinner(f"Indexing {saved_path.name}..."):
                    existing_id = get_indexed_document_id(saved_path.name, settings)
                    result = index_file_bytes(
                        saved_path.name,
                        raw_bytes,
                        store,
                        settings,
                        existing_doc_id=existing_id,
                    )
                _display_index_result(result)
            except Exception as exc:
                st.error(f"Failed to index {uploaded.name}: {exc}")

if index_folder_clicked:
    store = get_store_or_error()
    if store is not None:
        files = sorted(
            path for path in settings.documents_dir.iterdir()
            if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
        ) if settings.documents_dir.exists() else []
        if not files:
            st.warning(f"No supported documents found in {settings.documents_dir}")
        else:
            for path in files:
                try:
                    with st.spinner(f"Indexing {path.name}..."):
                        existing_id = get_indexed_document_id(path.name, settings)
                        result = index_file_bytes(
                            path.name,
                            path.read_bytes(),
                            store,
                            settings,
                            existing_doc_id=existing_id,
                        )
                    _display_index_result(result)
                except Exception as exc:
                    st.error(f"Failed to index {path.name}: {exc}")

st.caption(f"Local document folder: {settings.documents_dir}")
st.divider()
st.header("2. Ask questions about indexed documents")

if "chat_history" not in st.session_state:
    st.session_state.chat_history = []

for message in st.session_state.chat_history:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        if message.get("sources"):
            _render_evidence_items(message["sources"], expanded=False)

question = st.chat_input("Ask a question grounded in your uploaded documents...")
if question:
    st.session_state.chat_history.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)

    with st.chat_message("assistant"):
        store = get_store_or_error()
        if store is not None:
            try:
                stats = get_index_stats(settings)
                with st.spinner("Searching documents and preparing an answer..."):
                    rag_response = answer_question(
                        question,
                        store,
                        settings,
                        index_chunk_count=stats["chunk_count"],
                    )
                if rag_response.error:
                    st.warning(rag_response.answer)
                    st.caption(f"API detail: {rag_response.error}")
                elif rag_response.index_empty:
                    st.warning(rag_response.answer)
                else:
                    st.markdown(rag_response.answer)
                    if rag_response.model_used and rag_response.model_used != settings.chat_model:
                        st.caption(
                            f"Answered using fallback model `{rag_response.model_used}` "
                            f"because `{settings.chat_model}` was temporarily unavailable/rate-limited."
                        )
                _render_evidence_items(rag_response.evidence, expanded=True)

                serialized_sources = [
                    {
                        "label": item.label,
                        "source": item.source,
                        "file_type": item.file_type,
                        "page": item.page,
                        "chunk_index": item.chunk_index,
                        "score": item.score,
                        "content": item.content,
                    }
                    for item in rag_response.evidence
                ]
                st.session_state.chat_history.append(
                    {
                        "role": "assistant",
                        "content": rag_response.answer,
                        "sources": serialized_sources,
                    }
                )
            except Exception as exc:
                st.error(f"Question failed: {exc}")
