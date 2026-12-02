from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from frontend.pages.helpers import save_uploaded_to_dir
from frontend.styles.theme import status_pill
from src.config import Settings
from src.sql_executor import _extract_table_references
from src.sql_qa import answer_sql_question
from src.sql_schema import inspect_business_schema
from src.structured_ingestion import (
    STRUCTURED_EXTENSIONS,
    load_structured_file_bytes,
    validate_structured_input,
)


def _display_structured_results(results, schema_name: str) -> None:
    for res in results:
        if res.status in ("loaded", "replaced"):
            action = "Loaded" if res.status == "loaded" else "Updated"
            st.success(f"{action} `{schema_name}.{res.table_name}` ({res.row_count} rows, {res.column_count} cols)")
        else:
            st.info(f"Skipped `{schema_name}.{res.table_name}`: unchanged file already loaded.")
        for warning in res.warnings:
            st.warning(warning)


def render_sql_lab_page(settings: Settings, sys_status: dict[str, Any]) -> None:
    """Render Tab 4: Structured schema explorer & Read-Only NL-to-SQL interface."""
    st.markdown('<div class="mwi-hero-title">SQL Lab (Read-Only)</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="mwi-hero-sub">Explore database schemas and query enterprise metrics safely through AST-validated, read-only natural-language SQL.</div>',
        unsafe_allow_html=True,
    )

    pg_conn = sys_status["pg_health"]["connected"]
    st.markdown(
        f"{status_pill('PostgreSQL biz: Connected' if pg_conn else 'PostgreSQL biz: Unavailable', 'green' if pg_conn else 'red')} "
        + status_pill(f"SQLite DB: {len(sys_status['sqlite_tables'])} tables", "green" if sys_status["sqlite_tables"] else "amber")
        + " "
        + status_pill("Read-Only AST Guard Active", "slate"),
        unsafe_allow_html=True,
    )

    try:
        current_tables = inspect_business_schema(settings, sample_limit=3)
    except Exception as exc:
        current_tables = []
        if pg_conn:
            st.error(f"PostgreSQL schema inspection failed: {exc}")

    with st.expander("Upload & Load Structured Datasets (CSV, XLSX, SQLite)", icon=":material/table_view:", expanded=False):
        structured_uploads = st.file_uploader(
            "Select CSV, Excel (.xlsx), or SQLite (.db/.sqlite) files",
            type=["csv", "xlsx", "db", "sqlite", "sqlite3"],
            accept_multiple_files=True,
            key="structured_uploader",
        )
        sc1, sc2 = st.columns(2)
        with sc1:
            load_uploads_clicked = st.button(
                "Save and load uploaded datasets",
                type="primary",
                disabled=not structured_uploads,
                width="stretch",
            )
        with sc2:
            load_folder_clicked = st.button(
                "Load datasets from data/ folders",
                width="stretch",
            )

        if load_uploads_clicked and structured_uploads:
            for uploaded in structured_uploads:
                try:
                    saved_path, raw_bytes = save_uploaded_to_dir(
                        uploaded, settings.structured_dir, validate_structured_input, settings
                    )
                    with st.spinner(f"Loading {saved_path.name} into schema `{settings.sql_schema_name}`..."):
                        results = load_structured_file_bytes(saved_path.name, raw_bytes, settings)
                    _display_structured_results(results, settings.sql_schema_name)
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
            for folder, exts in candidate_dirs:
                if folder.exists():
                    files.extend(sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in exts))
            if not files:
                st.warning("No structured files found in data directories.")
            else:
                for path in files:
                    try:
                        with st.spinner(f"Loading {path.name}..."):
                            results = load_structured_file_bytes(path.name, path.read_bytes(), settings)
                        _display_structured_results(results, settings.sql_schema_name)
                    except Exception as exc:
                        st.error(f"Failed to load {path.name}: {exc}")

    if current_tables:
        with st.expander(f"Available Tables & Schemas ({len(current_tables)} in `{settings.sql_schema_name}`)", icon=":material/schema:", expanded=False):
            for tbl in current_tables:
                st.markdown(f"**`{settings.sql_schema_name}.{tbl.table_name}`** — `{tbl.row_count}` row(s)")
                st.caption(", ".join(f"`{col}` ({dtype})" for col, dtype in tbl.columns))
                if tbl.sample_rows:
                    st.dataframe(pd.DataFrame(tbl.sample_rows), width="stretch", hide_index=True)

    st.markdown("**Natural-Language Read-Only SQL Query**")
    for msg in st.session_state.get("sql_history", []):
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("sql"):
                with st.expander("Generated SQL & Returned Rows", expanded=False):
                    st.code(msg["sql"], language="sql")
                    if msg.get("rows"):
                        st.dataframe(pd.DataFrame(msg["rows"]), width="stretch", hide_index=True)

    sql_question = st.chat_input("Ask a question over structured business tables (e.g. payout totals, strikes by tier)...", key="sql_chat_input")
    if sql_question:
        st.session_state.sql_history.append({"role": "user", "content": sql_question})
        with st.chat_message("user"):
            st.markdown(sql_question)

        with st.chat_message("assistant"):
            try:
                with st.spinner("Inspecting schema, validating read-only SELECT, and executing query..."):
                    sql_res = answer_sql_question(sql_question, settings, schema_tables=current_tables)
                if sql_res.error:
                    st.warning(sql_res.answer)
                    st.caption(f"Query detail: {sql_res.error}")
                elif sql_res.schema_empty:
                    st.warning(sql_res.answer)
                else:
                    st.markdown(sql_res.answer)
                    if sql_res.model_used and sql_res.model_used != settings.chat_model:
                        st.caption(f"Failover model used: `{sql_res.model_used}`")

                is_technical = st.session_state.get("ui_view_mode", "Business View") == "Technical View"
                if sql_res.sql:
                    refs = sorted({f"{sch or settings.sql_schema_name}.{tbl}" for sch, tbl in _extract_table_references(sql_res.sql)})
                    ref_txt = f" · Source refs: {', '.join(f'`{r}`' for r in refs)}" if refs else ""
                    trunc_note = " · truncated to MAX_SQL_ROWS" if sql_res.truncated else ""
                    timing_txt = f" · {sql_res.execution_ms} ms" if (is_technical and sql_res.execution_ms is not None) else ""
                    st.caption(f"{sql_res.row_count} row(s){timing_txt}{trunc_note}{ref_txt}")
                    if sql_res.rows:
                        st.dataframe(pd.DataFrame(sql_res.rows), width="stretch", hide_index=True)
                    with st.expander("Generated Read-Only SQL & Technical Debug Details", expanded=is_technical):
                        st.code(sql_res.sql, language="sql")

                st.session_state.sql_history.append(
                    {
                        "role": "assistant",
                        "content": sql_res.answer,
                        "sql": sql_res.sql,
                        "rows": sql_res.rows,
                    }
                )
            except Exception as exc:
                st.error(f"SQL query failed: {exc}")
