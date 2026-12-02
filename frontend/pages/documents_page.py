from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from frontend.pages.helpers import get_store_or_error, save_uploaded_to_dir
from src.config import Settings
from src.ingestion import SUPPORTED_EXTENSIONS, index_file_bytes, validate_file_input
from src.rag import answer_question
from src.vector_store import get_index_stats, get_indexed_document_id


def _display_index_result(result) -> None:
    if result.status in ("indexed", "replaced"):
        action = "Indexed" if result.status == "indexed" else "Updated"
        st.success(f"{action} `{result.source}` ({result.chunk_count} chunk(s))")
    elif result.status == "skipped_unchanged":
        st.info(f"Skipped `{result.source}`: unchanged content already indexed.")
    else:
        st.warning(f"Skipped `{result.source}`: no selectable text extracted.")
    for warning in result.warnings:
        st.warning(warning)


def _render_evidence_items(sources: list[dict[str, Any] | Any], expanded: bool = False) -> None:
    if not sources:
        return
    is_technical = st.session_state.get("ui_view_mode", "Business View") == "Technical View"
    with st.expander(f"Retrieved Passages & Citations ({len(sources)})", expanded=expanded):
        for source in sources:
            item = (
                source
                if isinstance(source, dict)
                else {
                    "label": source.label,
                    "source": source.source,
                    "file_type": source.file_type,
                    "page": source.page,
                    "chunk_index": source.chunk_index,
                    "score": source.score,
                    "content": source.content,
                }
            )
            page_txt = f"page {item['page']}" if item.get("page") is not None else f"{str(item.get('file_type', 'doc')).upper()} (no PDF page)"
            tech_txt = ""
            if is_technical:
                chunk_txt = f", chunk {item['chunk_index']}" if item.get("chunk_index") is not None else ""
                score_txt = f" · cosine distance `{item['score']:.4f}`" if item.get("score") is not None else ""
                tech_txt = f"{chunk_txt}{score_txt}"
            st.markdown(f"**[{item['label']}] `{item['source']}`** ({page_txt}{tech_txt})")
            st.code(item["content"][:1200], language="text")


def render_documents_page(settings: Settings, sys_status: dict[str, Any]) -> None:
    """Render Tab 3: Document ingestion, indexed document catalog, and grounded RAG search."""
    st.markdown('<div class="mwi-hero-title">Document RAG Workspace</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="mwi-hero-sub">Upload policies, reports, or contracts for idempotent chunking into pgvector and grounded page-cited search.</div>',
        unsafe_allow_html=True,
    )

    pg = sys_status["pg_health"]
    m1, m2, m3 = st.columns(3)
    m1.metric("Vector Store", "Connected" if pg["connected"] else "Unavailable")
    m2.metric("Indexed Documents", str(pg["document_count"]))
    m3.metric("Total Chunks", str(pg["chunk_count"]))

    with st.expander("Upload & Index Documents (PDF, DOCX, TXT, MD)", icon=":material/upload_file:", expanded=False):
        uploaded_files = st.file_uploader(
            "Select PDF, DOCX, TXT, or Markdown documents",
            type=["pdf", "docx", "txt", "md"],
            accept_multiple_files=True,
            key="doc_uploader",
        )
        c1, c2 = st.columns(2)
        with c1:
            index_uploads_clicked = st.button(
                "Save and index uploaded files",
                type="primary",
                disabled=not uploaded_files,
                width="stretch",
            )
        with c2:
            index_folder_clicked = st.button(
                "Index files already in data/documents",
                width="stretch",
            )

        if index_uploads_clicked and uploaded_files:
            store = get_store_or_error()
            if store is not None:
                for uploaded in uploaded_files:
                    try:
                        saved_path, raw_bytes = save_uploaded_to_dir(
                            uploaded, settings.documents_dir, validate_file_input, settings
                        )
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
                files = (
                    sorted(p for p in settings.documents_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS)
                    if settings.documents_dir.exists()
                    else []
                )
                if not files:
                    st.warning(f"No supported documents found in `{settings.documents_dir}`.")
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

    if pg.get("sources"):
        with st.expander(f"Indexed Document Library ({len(pg['sources'])} files)", icon=":material/library_books:", expanded=False):
            st.dataframe(pd.DataFrame(pg["sources"]), width="stretch", hide_index=True)

    st.markdown("**Search & Question Answering**")
    for msg in st.session_state.get("chat_history", []):
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("sources"):
                _render_evidence_items(msg["sources"], expanded=False)

    question = st.chat_input("Search policies, SLAs, contracts, and postmortems...", key="doc_chat_input")
    if question:
        st.session_state.chat_history.append({"role": "user", "content": question})
        with st.chat_message("user"):
            st.markdown(question)

        with st.chat_message("assistant"):
            store = get_store_or_error()
            if store is not None:
                try:
                    stats = get_index_stats(settings)
                    with st.spinner("Searching pgvector index & generating cited answer..."):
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
                            st.caption(f"Failover model used: `{rag_response.model_used}`")
                    _render_evidence_items(rag_response.evidence, expanded=True)

                    serialized = [
                        {
                            "label": it.label,
                            "source": it.source,
                            "file_type": it.file_type,
                            "page": it.page,
                            "chunk_index": it.chunk_index,
                            "score": it.score,
                            "content": it.content,
                        }
                        for it in rag_response.evidence
                    ]
                    st.session_state.chat_history.append(
                        {"role": "assistant", "content": rag_response.answer, "sources": serialized}
                    )
                except Exception as exc:
                    st.error(f"Document search failed: {exc}")
