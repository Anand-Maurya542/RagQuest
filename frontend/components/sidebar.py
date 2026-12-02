from __future__ import annotations

import html
from typing import Any

import streamlit as st

from frontend.state import format_relative_time
from frontend.styles.theme import THEME_COLORS, lucide_svg, render_html_block, status_pill
from src.config import Settings


def render_sidebar(settings: Settings, sys_status: dict[str, Any]) -> None:
    """Render compact collapsible sidebar: summary metrics, recent runs, settings, and technical diagnostics."""
    is_running = st.session_state.get("active_investigation_job") is not None

    with st.sidebar:
        health_label, health_tone = sys_status["overall_health"]
        render_html_block(
            f"""
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:0.65rem;">
                <div style="display:flex;align-items:center;gap:0.5rem;font-weight:650;font-size:0.96rem;color:{THEME_COLORS["text"]};">
                    <span>{lucide_svg("shield", size=17, color=THEME_COLORS["accent"])}</span>
                    <span>MWI Intelligence</span>
                </div>
                {status_pill(health_label, health_tone)}
            </div>
            """
        )

        # Compact inventory counts (per-source cards live exclusively in Investigate main workspace)
        pg = sys_status["pg_health"]
        doc_count = pg["document_count"] if pg["connected"] else sys_status["sources"]["documents"]["metric"].split(" docs")[0]
        chunk_count = pg["chunk_count"]
        sql_tbl_cnt = len(sys_status["sqlite_tables"]) or len(sys_status["biz_tables"])
        c1, c2, c3 = st.columns(3)
        c1.metric("Docs", str(doc_count))
        c2.metric("Chunks", str(chunk_count))
        c3.metric("Tables", str(sql_tbl_cnt))

        # Recent Investigations (question + relative timestamp + colored status dot; run ID small/hover)
        history = st.session_state.get("investigation_history", [])
        if history:
            st.markdown(
                f'<div style="font-size:0.72rem;color:{THEME_COLORS["muted"]};text-transform:uppercase;letter-spacing:0.05em;margin:0.75rem 0 0.35rem 0;">Recent Investigations</div>',
                unsafe_allow_html=True,
            )
            for item in history[:5]:
                inv_id = item["investigation_id"]
                status = str(item.get("completion_status", "Unknown"))
                dot_cls = "mwi-dot-green" if status == "Complete" else ("mwi-dot-red" if status == "Failed" else "mwi-dot-amber")
                raw_q = " ".join(str(item.get("problem") or "Untitled investigation").split())
                short_q = raw_q[:48] + ("..." if len(raw_q) > 48 else "")
                rel_ts = format_relative_time(item.get("created_at_utc"))

                render_html_block(
                    f"""
                    <div class="mwi-recent-row" title="Run {html.escape(inv_id)} · {html.escape(status)}">
                        <span><span class="mwi-dot {dot_cls}"></span>{html.escape(status)} · {html.escape(rel_ts)}</span>
                        <span style="opacity:0.8;">{html.escape(inv_id)}</span>
                    </div>
                    """
                )
                if st.button(
                    short_q,
                    key=f"side_load_{inv_id}",
                    help=f"{raw_q} ({inv_id})",
                    disabled=is_running,
                    width="stretch",
                ):
                    st.session_state.latest_investigation = item["state"]
                    st.session_state.m5_problem_input = item.get("problem", "")
                    st.session_state.selected_citation_key = None
                    st.rerun()

        # Execution & Session Settings (kept completely outside Results scroll area)
        with st.expander("Investigation Settings", icon=":material/settings:", expanded=False):
            st.number_input(
                "Max Investigation Iterations",
                min_value=1,
                max_value=6,
                step=1,
                disabled=is_running,
                key="inv_max_iter",
            )
            st.checkbox(
                "Wait & retry on Gemini 429 limits",
                disabled=is_running,
                key="inv_rate_sleep",
                help="Waits briefly between retries when Gemini rate-limit responses occur.",
            )
            st.markdown('<span class="mwi-danger-marker"></span>', unsafe_allow_html=True)
            if st.button(
                "Clear Current Investigation",
                key="inv_clear_state",
                disabled=is_running,
                width="stretch",
            ):
                st.session_state["latest_investigation"] = None
                st.session_state["inv_last_error"] = None
                st.session_state["selected_citation_key"] = None
                st.session_state["show_gap_closure_plan"] = False
                st.rerun()

        # Technical Diagnostics (developer telemetry & internal settings)
        fallback_txt = ", ".join(settings.chat_fallback_models) if settings.chat_fallback_models else "None"
        with st.expander("Technical Diagnostics", icon=":material/tune:", expanded=False):
            st.caption(f"**Fallback models:** `{fallback_txt}`")
            st.caption(f"**Embeddings:** `{settings.embedding_model}` (`{settings.embedding_dimensions}d`)")
            st.caption(f"**Chunking & retrieval:** `size={settings.chunk_size}`, `overlap={settings.chunk_overlap}`, `top_k={settings.retrieval_top_k}`")
            st.caption(f"**pgvector:** `{'Enabled' if pg.get('pgvector_enabled') else 'Unavailable'}` (`{pg.get('vector_dimension') or settings.embedding_dimensions}d`)")
            st.caption(f"**PostgreSQL schema:** `{settings.sql_schema_name}` ({len(sys_status['biz_tables'])} tables) | **SQLite:** {len(sys_status['sqlite_tables'])} tables (read-only)")
            st.caption(f"**SQL Guard:** `max_rows={settings.max_sql_rows}`, `timeout={settings.sql_timeout_ms}ms`, `max_agent_steps={settings.max_agent_steps}`")
            if pg.get("error"):
                st.warning("Vector store connection check reported an error (see local Docker/service status).")
            if sys_status.get("biz_error"):
                st.caption("PostgreSQL business schema currently unavailable.")
            if pg.get("sources"):
                st.caption(f"Indexed doc files ({len(pg['sources'])}): " + ", ".join(s["source"] for s in pg["sources"][:6]) + ("..." if len(pg["sources"]) > 6 else ""))
