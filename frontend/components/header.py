from __future__ import annotations

from typing import Any

import streamlit as st

from frontend.styles.theme import SOURCE_META, THEME_COLORS, lucide_svg, render_html_block, status_pill
from src.config import Settings


def render_app_header(settings: Settings, sys_status: dict[str, Any]) -> None:
    """Render compact header with merged system+sources pill, single model badge, view toggle, and info menu."""
    health_label, health_tone = sys_status["overall_health"]
    ready_cnt = sys_status["ready_sources_count"]

    per_source_tooltip = " | ".join(
        f"{SOURCE_META[k]['label']}: {sys_status['sources'][k]['status']}"
        for k in ("documents", "sql", "logs", "emails", "slack")
    )
    merged_label = f"{ready_cnt}/5 Sources · {health_label}"

    col_main, col_info = st.columns([11, 2], vertical_alignment="center")
    with col_main:
        pills_html = (
            f"{status_pill(merged_label, health_tone, tooltip=per_source_tooltip)} "
            f"{status_pill(settings.chat_model, 'slate')}"
        )
        render_html_block(
            f"""
            <div class="mwi-header">
                <div class="mwi-brand">
                    <div class="mwi-brand-mark">{lucide_svg("radar", size=18, color=THEME_COLORS["accent"])}</div>
                    <div>
                        <div class="mwi-brand-title">MWI Intelligence</div>
                        <div class="mwi-brand-sub">Multi-Source Business Investigation Platform</div>
                    </div>
                </div>
                <div class="mwi-header-meta">{pills_html}</div>
            </div>
            """
        )
    with col_info:
        with st.popover("Platform Info", icon=":material/info:", width="stretch"):
            st.markdown("**MWI Intelligence Modules**")
            st.caption(
                "• **Investigate:** Autonomous 5-source business investigation & report synthesis\n"
                "• **Orchestrator:** Multi-source Q&A with selective routing & UTC timeline\n"
                "• **Documents:** Policy & report search with exact page citations\n"
                "• **SQL Lab:** Read-only natural-language analytics across enterprise tables"
            )
            st.caption("Use Technical Diagnostics in the sidebar for embedding, chunking, and database telemetry.")

    v_left, v_right = st.columns([4, 8], vertical_alignment="center")
    with v_left:
        view_mode = st.radio(
            "Information View",
            ["Business View", "Technical View"],
            horizontal=True,
            key="ui_view_mode",
            label_visibility="collapsed",
        )
    with v_right:
        if view_mode == "Technical View":
            st.caption("Technical View: showing LangGraph routing, tool traces, SQL text, retrieval metadata & timings.")
        else:
            st.caption("Business View: showing investigation questions, key conclusions, business impact & evidence.")
