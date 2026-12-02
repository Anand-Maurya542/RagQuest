from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from src.config import get_settings
from src.ingestion import SUPPORTED_EXTENSIONS, index_file_bytes, validate_file_input
from src.investigation_graph import run_business_investigation
from src.models import EvidenceItem
from src.orchestrator import run_orchestrator
from src.rag import answer_question
from src.sql_qa import answer_sql_question
from src.sql_schema import inspect_business_schema
from src.structured_ingestion import (
    STRUCTURED_EXTENSIONS,
    load_structured_file_bytes,
    validate_structured_input,
)
from src.vector_store import (
    check_database_health,
    get_index_stats,
    get_indexed_document_id,
    get_vector_store,
)

st.set_page_config(page_title="Business Intelligence Assistant", page_icon="🔎", layout="wide")
st.title("🔎 Multi-Source Business Intelligence Assistant")
st.caption(
    "Milestone 1 (Document RAG) + Milestone 2 (Read-Only SQL) + "
    "Milestone 3 (LangGraph Orchestrator) + Milestone 5 (Business Investigation)"
)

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


def _render_orchestration_details(payload: dict, expanded: bool = False) -> None:
    route = payload.get("route", "unknown")
    route_reason = payload.get("route_explanation", "")
    tools_executed = payload.get("tools_executed", [])
    tool_status = payload.get("tool_status", {})
    evidence_records = payload.get("evidence_records", [])
    sql_details = payload.get("sql_details")
    doc_chunks = payload.get("doc_chunks", [])
    analysis = payload.get("analysis")
    errors = payload.get("errors", [])

    st.caption(
        f"**Selected route:** `{route}` | **Tools executed:** "
        f"{', '.join(tools_executed) if tools_executed else 'none (direct)'}"
    )
    if route_reason:
        st.caption(f"Routing rationale: {route_reason}")

    with st.expander("Orchestration details, evidence citations & tool outputs", expanded=expanded):
        if tool_status:
            st.markdown("**Tool execution status**")
            st.json(tool_status)

        if errors:
            st.markdown("**Errors / fallback notices**")
            for err in errors:
                st.warning(err)

        if evidence_records:
            st.markdown("**Aggregated evidence citations**")
            for rec in evidence_records:
                st.markdown(f"- **`[{rec['evidence_id']}]`** ({rec['source_type']}) — `{rec['source_reference']}`")

        if sql_details and sql_details.get("sql"):
            st.markdown("**SQL query details**")
            st.code(sql_details["sql"], language="sql")
            st.caption(
                f"Tables: {', '.join(sql_details.get('table_names', [])) or 'N/A'} | "
                f"Rows: {sql_details.get('row_count', 0)}"
                + (f" | {sql_details['execution_ms']} ms" if sql_details.get("execution_ms") is not None else "")
            )
            if sql_details.get("rows"):
                st.dataframe(pd.DataFrame(sql_details["rows"]), width="stretch", hide_index=True)

        if doc_chunks:
            st.markdown("**Retrieved document references**")
            for chunk in doc_chunks:
                page_txt = f", page {chunk['page']}" if chunk.get("page") is not None else ", no PDF page"
                st.markdown(f"**{chunk['source']}{page_txt}** (`{chunk['chunk_id']}`)")
                st.caption(chunk["text"][:1000])

        if analysis:
            if analysis.get("numeric_comparisons") or analysis.get("conflicts"):
                st.markdown("**Deterministic cross-source analysis**")
                for conflict in analysis.get("conflicts", []):
                    st.warning(conflict)
                if analysis.get("numeric_comparisons"):
                    st.dataframe(pd.DataFrame(analysis["numeric_comparisons"]), width="stretch", hide_index=True)


def _serialize_orchestrator_state(state: dict) -> dict:
    classification = state.get("classification")
    sql_res = state.get("sql_result")
    doc_res = state.get("document_result")
    analysis = state.get("analysis")
    return {
        "route": classification.route if classification else "direct",
        "route_explanation": classification.explanation if classification else "",
        "tools_executed": list(state.get("tools_executed", [])),
        "tool_status": dict(state.get("tool_status", {})),
        "evidence_records": [r.model_dump() for r in state.get("evidence_records", [])],
        "sql_details": sql_res.model_dump() if sql_res else None,
        "doc_chunks": [c.model_dump() for c in doc_res.chunks] if doc_res else [],
        "analysis": analysis.model_dump() if analysis else None,
        "errors": list(state.get("errors", [])),
        "model_used": state.get("model_used"),
    }


def _save_to_dir(uploaded_file, target_dir: Path, validate_fn) -> tuple[Path, bytes]:
    raw = uploaded_file.getvalue()
    clean_name, _ = validate_fn(
        uploaded_file.name,
        raw,
        max_bytes=settings.max_upload_bytes,
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / clean_name
    target.write_bytes(raw)
    return target, raw


def get_store_or_error(show_ui_error: bool = True):
    try:
        return get_vector_store()
    except Exception as exc:
        if show_ui_error:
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


def _display_structured_results(results) -> None:
    for res in results:
        if res.status == "loaded":
            st.success(
                f"Loaded `{settings.sql_schema_name}.{res.table_name}` from {res.source}: "
                f"{res.row_count} rows, {res.column_count} columns"
            )
        elif res.status == "replaced":
            st.success(
                f"Updated `{settings.sql_schema_name}.{res.table_name}` from {res.source}: "
                f"{res.row_count} rows, {res.column_count} columns"
            )
        else:
            st.info(f"Skipped `{settings.sql_schema_name}.{res.table_name}`: unchanged file already loaded")
        for warning in res.warnings:
            st.warning(warning)


with st.sidebar:
    st.subheader("System status")
    st.success("Gemini API key configured")
    st.code(settings.chat_model, language="text")
    if settings.chat_fallback_models:
        st.caption(f"Fallback models: {', '.join(settings.chat_fallback_models)}")
    st.caption(f"Embedding: {settings.embedding_model} ({settings.embedding_dimensions}d)")
    st.caption(f"Chunking: size={settings.chunk_size}, overlap={settings.chunk_overlap} | Top-K={settings.retrieval_top_k}")

    try:
        db_health = check_database_health(settings)
        st.success(
            f"pgvector ready ({db_health['document_count']} docs, {db_health['chunk_count']} chunks)"
        )
        if db_health["sources"]:
            with st.expander("Indexed documents (Milestone 1)"):
                for src in db_health["sources"]:
                    st.caption(f"• {src['source']} ({src['file_type']}, {src['chunk_count']} chunks)")
    except Exception as exc:
        st.error(f"Database unavailable: {exc}")

    try:
        schema_tables = inspect_business_schema(settings, sample_limit=1)
        st.info(f"SQL schema `{settings.sql_schema_name}`: {len(schema_tables)} table(s)")
        if schema_tables:
            with st.expander("Business tables (Milestone 2)"):
                for tbl in schema_tables:
                    st.caption(f"• {settings.sql_schema_name}.{tbl.table_name} ({tbl.row_count} rows)")
    except Exception as exc:
        st.warning(f"Could not inspect SQL schema: {exc}")

    st.divider()
    st.caption(f"Docs folder: {settings.documents_dir}")
    st.caption(f"Structured folder: {settings.structured_dir}")


orch_tab, doc_tab, sql_tab, inv_tab = st.tabs(
    [
        "🧠 Multi-Source Orchestrator (Milestone 3)",
        "📄 Document RAG (Milestone 1)",
        "🗄️ Structured Data & SQL (Milestone 2)",
        "🧭 Business Investigation (Milestone 5)",
    ]
)

with orch_tab:
    st.header("Ask questions across documents and PostgreSQL tables")
    st.caption(
        "LangGraph `StateGraph` classifies each question (`documents`, `sql`, `both`, or `direct`), "
        "runs only required tools, aggregates evidence, performs deterministic checks, and synthesizes a 6-part report."
    )

    if "orchestrator_history" not in st.session_state:
        st.session_state.orchestrator_history = []

    for msg in st.session_state.orchestrator_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("details"):
                _render_orchestration_details(msg["details"], expanded=False)

    orch_question = st.chat_input(
        "Ask a document, SQL, cross-source, or conversational question...",
        key="orchestrator_chat_input",
    )
    if orch_question:
        st.session_state.orchestrator_history.append({"role": "user", "content": orch_question})
        with st.chat_message("user"):
            st.markdown(orch_question)

        with st.chat_message("assistant"):
            store = get_store_or_error(show_ui_error=False)
            try:
                with st.spinner("Classifying query, running LangGraph workflow, and synthesizing evidence..."):
                    final_state = run_orchestrator(orch_question, settings, vector_store=store)
                st.markdown(final_state["final_response"])
                details = _serialize_orchestrator_state(final_state)
                if details.get("model_used") and details["model_used"] != settings.chat_model:
                    st.caption(f"Model used: `{details['model_used']}` (fallback from `{settings.chat_model}`)")
                _render_orchestration_details(details, expanded=True)
                st.session_state.orchestrator_history.append(
                    {
                        "role": "assistant",
                        "content": final_state["final_response"],
                        "details": details,
                    }
                )
            except Exception as exc:
                st.error(f"Orchestration failed: {exc}")

with doc_tab:
    st.header("1. Add and index unstructured documents")
    uploaded_files = st.file_uploader(
        "Choose PDF, DOCX, TXT, or Markdown documents",
        type=["pdf", "docx", "txt", "md"],
        accept_multiple_files=True,
        key="doc_uploader",
    )

    col1, col2 = st.columns(2)
    with col1:
        index_uploads_clicked = st.button(
            "Save and index uploaded files",
            type="primary",
            disabled=not uploaded_files,
            width="stretch",
        )
    with col2:
        index_folder_clicked = st.button(
            "Index files already in data/documents",
            width="stretch",
        )

    if index_uploads_clicked and uploaded_files:
        store = get_store_or_error()
        if store is not None:
            for uploaded in uploaded_files:
                try:
                    saved_path, raw_bytes = _save_to_dir(
                        uploaded, settings.documents_dir, validate_file_input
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

    st.divider()
    st.header("2. Ask questions about indexed documents")

    if "chat_history" not in st.session_state:
        st.session_state.chat_history = []

    for message in st.session_state.chat_history:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            if message.get("sources"):
                _render_evidence_items(message["sources"], expanded=False)

    question = st.chat_input("Ask a question grounded in your uploaded documents...", key="doc_chat_input")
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


with sql_tab:
    st.header("1. Load CSV / Excel / SQLite tables into PostgreSQL")
    st.caption(
        f"Structured tables are stored in schema `{settings.sql_schema_name}` (strictly separate from "
        f"`public.{settings.vector_table_name}`) and queried with validated read-only SELECT statements."
    )

    structured_uploads = st.file_uploader(
        "Choose CSV, Excel (.xlsx), or SQLite (.db / .sqlite) datasets",
        type=["csv", "xlsx", "db", "sqlite", "sqlite3"],
        accept_multiple_files=True,
        key="structured_uploader",
    )

    scol1, scol2 = st.columns(2)
    with scol1:
        load_uploads_clicked = st.button(
            "Save and load uploaded datasets",
            type="primary",
            disabled=not structured_uploads,
            width="stretch",
        )
    with scol2:
        load_folder_clicked = st.button(
            "Load datasets from data/ (structured, database, logs/*.csv)",
            width="stretch",
        )

    if load_uploads_clicked and structured_uploads:
        for uploaded in structured_uploads:
            try:
                saved_path, raw_bytes = _save_to_dir(
                    uploaded, settings.structured_dir, validate_structured_input
                )
                with st.spinner(f"Loading {saved_path.name} into PostgreSQL..."):
                    results = load_structured_file_bytes(saved_path.name, raw_bytes, settings)
                _display_structured_results(results)
            except Exception as exc:
                st.error(f"Failed to load {uploaded.name}: {exc}")

    if load_folder_clicked:
        data_root = settings.structured_dir.parent
        candidate_dirs = [
            (settings.structured_dir, STRUCTURED_EXTENSIONS),
            (data_root / "database", {".db", ".sqlite", ".sqlite3"}),
            (data_root / "logs", {".csv"}),
        ]
        files: list[Path] = []
        for folder, allowed_exts in candidate_dirs:
            if folder.exists():
                files.extend(
                    sorted(
                        path for path in folder.iterdir()
                        if path.is_file() and path.suffix.lower() in allowed_exts
                    )
                )
        if not files:
            st.warning(f"No CSV/XLSX/DB files found in {settings.structured_dir}, data/database, or data/logs.")
        else:
            for path in files:
                try:
                    with st.spinner(f"Loading {path.name} into PostgreSQL..."):
                        results = load_structured_file_bytes(path.name, path.read_bytes(), settings)
                    _display_structured_results(results)
                except Exception as exc:
                    st.error(f"Failed to load {path.name}: {exc}")

    try:
        current_tables = inspect_business_schema(settings, sample_limit=3)
    except Exception as exc:
        current_tables = []
        st.error(f"Schema inspection failed: {exc}")

    if current_tables:
        with st.expander("Inspect loaded table schemas & sample rows", expanded=False):
            for tbl in current_tables:
                st.markdown(f"**`{settings.sql_schema_name}.{tbl.table_name}`** — {tbl.row_count} rows")
                cols_text = ", ".join(f"`{name}` ({dtype})" for name, dtype in tbl.columns)
                st.caption(cols_text)
                if tbl.sample_rows:
                    st.dataframe(pd.DataFrame(tbl.sample_rows), width="stretch", hide_index=True)

    st.divider()
    st.header("2. Ask structured business questions (Read-Only NL-to-SQL)")

    if "sql_history" not in st.session_state:
        st.session_state.sql_history = []

    for msg in st.session_state.sql_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("sql"):
                with st.expander("SQL query & returned rows"):
                    st.code(msg["sql"], language="sql")
                    if msg.get("rows"):
                        st.dataframe(pd.DataFrame(msg["rows"]), width="stretch", hide_index=True)

    sql_question = st.chat_input(
        "Ask a question over your structured tables (e.g., payouts, totals, joins)...",
        key="sql_chat_input",
    )
    if sql_question:
        st.session_state.sql_history.append({"role": "user", "content": sql_question})
        with st.chat_message("user"):
            st.markdown(sql_question)

        with st.chat_message("assistant"):
            try:
                with st.spinner("Inspecting schema, generating read-only SQL, and querying PostgreSQL..."):
                    sql_res = answer_sql_question(sql_question, settings, schema_tables=current_tables)
                if sql_res.error:
                    st.warning(sql_res.answer)
                    st.caption(f"Detail: {sql_res.error}")
                elif sql_res.schema_empty:
                    st.warning(sql_res.answer)
                else:
                    st.markdown(sql_res.answer)
                    if sql_res.model_used and sql_res.model_used != settings.chat_model:
                        st.caption(f"Answered using fallback model `{sql_res.model_used}`.")

                if sql_res.sql:
                    with st.expander("SQL query & returned rows", expanded=True):
                        st.code(sql_res.sql, language="sql")
                        if sql_res.execution_ms is not None:
                            trunc_note = " (truncated to row limit)" if sql_res.truncated else ""
                            st.caption(f"Returned {sql_res.row_count} row(s) in {sql_res.execution_ms} ms{trunc_note}")
                        if sql_res.rows:
                            st.dataframe(pd.DataFrame(sql_res.rows), width="stretch", hide_index=True)

                st.session_state.sql_history.append(
                    {
                        "role": "assistant",
                        "content": sql_res.answer,
                        "sql": sql_res.sql,
                        "rows": sql_res.rows,
                    }
                )
            except Exception as exc:
                st.error(f"SQL question failed: {exc}")


with inv_tab:
    st.header("Autonomous Business Investigation Workspace (Milestone 5)")
    st.caption(
        "Decomposes an unfamiliar business problem, inspects available documents & SQL schemas, "
        "plans hypotheses, iteratively executes read-only tools, verifies findings, and generates a 13-section report."
    )

    problem_input = st.text_area(
        "Describe the business problem to investigate",
        placeholder="e.g., Investigate why creator payouts or operational incidents spiked in Q3 2026 and whether policies were followed.",
        height=100,
        key="m5_problem_input",
    )
    m5_col1, m5_col2 = st.columns([1, 3])
    with m5_col1:
        max_iter = st.number_input("Max investigation iterations", min_value=1, max_value=5, value=3, step=1)
    with m5_col2:
        st.write("")
        run_inv_clicked = st.button(
            "Run Business Investigation",
            type="primary",
            disabled=not problem_input.strip(),
            width="stretch",
        )

    if run_inv_clicked and problem_input.strip():
        store = get_store_or_error(show_ui_error=False)
        try:
            with st.spinner("Running problem understanding, data discovery, iterative tool execution, and report synthesis..."):
                inv_state = run_business_investigation(
                    problem_input.strip(),
                    settings,
                    vector_store=store,
                    max_iterations=int(max_iter),
                )
            st.session_state.latest_investigation = inv_state
        except Exception as exc:
            st.error(f"Business investigation failed: {exc}")

    inv_state = st.session_state.get("latest_investigation")
    if inv_state:
        understanding = inv_state.get("understanding")
        discovery = inv_state.get("discovery")
        plan = inv_state.get("plan")
        analytics = inv_state.get("analytics")
        findings = inv_state.get("verified_findings", [])
        records = inv_state.get("evidence_records", [])
        history = inv_state.get("tool_history", [])
        errors = inv_state.get("errors", [])

        st.success(
            f"Investigation complete | Category: `{understanding.problem_category if understanding else 'unknown'}` | "
            f"Iterations: {inv_state.get('iteration', 0)}/{inv_state.get('max_iterations', 3)} | "
            f"Evidence records: {len(records)} | Verified findings: {len(findings)}"
        )
        if inv_state.get("selected_sources"):
            st.caption("Selected data sources: " + " | ".join(inv_state["selected_sources"]))
        if errors:
            with st.expander(f"Warnings / fallback notices ({len(errors)})"):
                for err in errors:
                    st.warning(err)

        if plan:
            with st.expander("1. Investigation Plan & Hypotheses", expanded=True):
                st.markdown(f"**Main question:** {plan.main_question}")
                if plan.subquestions:
                    st.markdown("**Subquestions:**")
                    for sq in plan.subquestions:
                        st.markdown(f"- {sq}")
                if plan.hypotheses:
                    st.markdown("**Hypotheses:**")
                    for h in plan.hypotheses:
                        st.markdown(f"- **`{h.hypothesis_id}`** (`{h.status}`): {h.statement}")

        if discovery and (discovery.missing_data_gaps or discovery.data_quality_issues or discovery.table_relationships):
            with st.expander("2. Data Discovery, Relationships & Gaps"):
                if discovery.table_relationships:
                    st.markdown("**Detected SQL relationships:**")
                    for rel in discovery.table_relationships:
                        st.caption(f"• {rel}")
                if discovery.data_quality_issues:
                    st.markdown("**Data quality notes:**")
                    for issue in discovery.data_quality_issues:
                        st.warning(issue)
                if discovery.missing_data_gaps:
                    st.markdown("**Missing data gaps:**")
                    for gap in discovery.missing_data_gaps:
                        st.info(gap)

        if history:
            with st.expander(f"3. Tool Execution History ({len(history)} call(s))"):
                st.dataframe(
                    pd.DataFrame([h.model_dump() for h in history]),
                    width="stretch",
                    hide_index=True,
                )

        if findings:
            with st.expander(f"4. Verified Key Findings ({len(findings)}) — click to inspect evidence", expanded=True):
                ev_map = {r.evidence_id: r for r in records}
                for f in findings:
                    st.markdown(
                        f"**[{f.finding_id}]** {f.claim}  \n"
                        f"*Confidence:* `{f.confidence}` | *Source:* `{f.source_reference}` | "
                        f"*Method:* {f.calculation_methodology}"
                    )
                    if f.limitations:
                        st.caption(f"Limitations: {f.limitations}")
                    for ev_id in f.evidence_ids:
                        rec = ev_map.get(ev_id)
                        if rec:
                            st.code(f"[{rec.evidence_id}] {rec.source_reference}\n{rec.content[:600]}", language="text")

        if records:
            with st.expander(f"5. All Collected Evidence Records ({len(records)})"):
                for rec in records:
                    st.markdown(f"**[{rec.evidence_id}]** ({rec.source_type}) `{rec.source_reference}`")
                    st.caption(rec.content[:900])

        if analytics and (analytics.trends or analytics.segment_comparisons or analytics.correlations or analytics.contradictions):
            with st.expander("6. Deterministic Python Analytics"):
                for c in analytics.contradictions:
                    st.warning(f"Contradiction: {c}")
                if analytics.trends:
                    st.markdown("**Trends**")
                    st.dataframe(pd.DataFrame(analytics.trends), width="stretch", hide_index=True)
                if analytics.segment_comparisons:
                    st.markdown("**Segment comparisons**")
                    st.dataframe(pd.DataFrame(analytics.segment_comparisons), width="stretch", hide_index=True)
                if analytics.correlations:
                    st.markdown("**Correlations (correlation ≠ causation)**")
                    st.dataframe(pd.DataFrame(analytics.correlations), width="stretch", hide_index=True)

        st.divider()
        st.subheader("Final Business Investigation Report")
        report_md = inv_state.get("final_report", "")
        st.download_button(
            label="Download Report as Markdown (.md)",
            data=report_md,
            file_name="business_investigation_report.md",
            mime="text/markdown",
        )
        st.markdown(report_md)
