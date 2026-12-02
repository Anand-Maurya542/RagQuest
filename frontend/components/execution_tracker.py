from __future__ import annotations

import html
from typing import Any

import pandas as pd
import streamlit as st

from frontend.styles.theme import render_html_block, status_pill

EXECUTION_STAGES: tuple[tuple[str, str], ...] = (
    ("understand_problem", "1. Understanding the problem"),
    ("discover_data", "2. Discovering data sources"),
    ("plan_investigation", "3. Planning hypotheses"),
    ("execute_investigation_step", "4. Retrieving evidence"),
    ("analyze_and_verify", "5. Performing analysis & 6. Verifying findings"),
    ("generate_report", "7. Generating the report"),
)

_ALL_DISPLAY_STAGES: tuple[tuple[str, str], ...] = (
    ("1. Understanding the problem", "understand_problem"),
    ("2. Discovering data sources", "discover_data"),
    ("3. Planning hypotheses", "plan_investigation"),
    ("4. Retrieving evidence", "execute_investigation_step"),
    ("5. Performing analysis", "analyze_and_verify"),
    ("6. Verifying findings", "analyze_and_verify"),
    ("7. Generating the report", "generate_report"),
)


def derive_stage_statuses(state: dict[str, Any], active_node: str | None = None) -> list[tuple[str, str, str]]:
    """Derive honest backend stage states from real InvestigationState fields (no fabricated %)."""
    done_nodes: set[str] = set()
    if state.get("understanding") is not None:
        done_nodes.add("understand_problem")
    if state.get("discovery") is not None:
        done_nodes.add("discover_data")
    if state.get("plan") is not None:
        done_nodes.add("plan_investigation")
    if state.get("tool_history"):
        done_nodes.add("execute_investigation_step")
    if state.get("verified_findings") or state.get("source_execution"):
        done_nodes.add("analyze_and_verify")
    if state.get("final_report"):
        done_nodes.add("generate_report")

    rows: list[tuple[str, str, str]] = []
    for label, node_key in _ALL_DISPLAY_STAGES:
        if node_key in done_nodes:
            if node_key == "execute_investigation_step" and state.get("needs_more_investigation"):
                rows.append((label, "In Progress", "blue"))
            else:
                rows.append((label, "Completed", "green"))
        elif active_node == node_key:
            rows.append((label, "Running", "blue"))
        else:
            rows.append((label, "Pending", "neutral"))
    return rows


def render_execution_view(
    inv_state: dict[str, Any],
    active_node: str | None = None,
    expanded: bool = False,
) -> None:
    """Render real 7-stage backend progress, actual tool execution status, and retries/fallbacks."""
    is_technical = st.session_state.get("ui_view_mode", "Business View") == "Technical View"
    stages = derive_stage_statuses(inv_state, active_node=active_node)
    source_exec = inv_state.get("source_execution", [])
    history = inv_state.get("tool_history", [])
    errors = inv_state.get("errors", [])
    selected_sources = inv_state.get("selected_sources", [])
    planner_mode = inv_state.get("planner_mode", "pending")
    rep_status = inv_state.get("report_generation_status", "pending")

    st.markdown("**Execution Pipeline Stages**")
    stage_cols = st.columns(2)
    for idx, (label, badge_text, tone) in enumerate(stages):
        with stage_cols[idx % 2]:
            render_html_block(
                f"""
                <div class="mwi-stage-row">
                    <span>{html.escape(label)}</span>
                    {status_pill(badge_text, tone)}
                </div>
                """
            )

    if source_exec:
        with st.expander("Actual Source Execution Status (Available vs Selected vs Executed vs Results)", expanded=expanded or True):
            st.dataframe(
                pd.DataFrame([s.model_dump() if hasattr(s, "model_dump") else s for s in source_exec]),
                width="stretch",
                hide_index=True,
            )
    elif history:
        # During live streaming prior to analyze_and_verify, display honest tool call outcomes immediately
        live_rows = [
            {
                "iteration": h.iteration if hasattr(h, "iteration") else h.get("iteration"),
                "tool_name": h.tool_name if hasattr(h, "tool_name") else h.get("tool_name"),
                "status": h.status if hasattr(h, "status") else h.get("status"),
                "result_count": h.result_count if hasattr(h, "result_count") else h.get("result_count"),
                "summary": h.summary if hasattr(h, "summary") else h.get("summary"),
            }
            for h in history
        ]
        st.markdown("**Live Tool Execution Status**")
        st.dataframe(pd.DataFrame(live_rows), width="stretch", hide_index=True)

    if is_technical:
        if selected_sources:
            st.caption("Sources eligible from discovery: " + " | ".join(selected_sources))
        if planner_mode != "pending" or rep_status != "pending":
            st.caption(
                f"Planner mode: `{planner_mode}` · Report synthesis: `{rep_status}`"
                + (f" · Model: `{inv_state.get('model_used')}`" if inv_state.get("model_used") else "")
            )

    if history:
        with st.expander(f"Detailed Tool Call Log ({len(history)})", expanded=is_technical and expanded):
            st.dataframe(
                pd.DataFrame([h.model_dump() if hasattr(h, "model_dump") else h for h in history]),
                width="stretch",
                hide_index=True,
            )

    if errors:
        with st.expander(f"Fallback Notices & Execution Warnings ({len(errors)})", expanded=True):
            for err in errors:
                st.warning(err)
