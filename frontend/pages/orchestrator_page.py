from __future__ import annotations

import html
from typing import Any

import pandas as pd
import streamlit as st

from frontend.pages.helpers import get_store_or_error
from frontend.styles.theme import status_pill
from src.config import Settings
from src.orchestrator import run_orchestrator


def _serialize_orchestrator_state(state: dict[str, Any]) -> dict[str, Any]:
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


def _render_langgraph_diagram(active_route: str | None = None, active_tools: list[str] | None = None) -> None:
    """Render clean SVG diagram of the actual Milestone 3 LangGraph workflow without altering it."""
    tools = set(active_tools or [])

    def _box(x: int, y: int, w: int, h: int, title: str, sub: str, highlighted: bool) -> str:
        stroke = "#F05A5B" if highlighted else "#334155"
        fill = "#241920" if highlighted else "#131823"
        return (
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
            f'<text x="{x + w // 2}" y="{y + 20}" fill="#E6EAF2" font-size="11" font-weight="600" text-anchor="middle">{html.escape(title)}</text>'
            f'<text x="{x + w // 2}" y="{y + 34}" fill="#8E9BB0" font-size="9" text-anchor="middle">{html.escape(sub)}</text>'
        )

    svg = (
        '<svg viewBox="0 0 860 190" width="100%" style="background:#0F141E;border:1px solid #252E42;border-radius:10px;margin-bottom:0.75rem;">'
        '<defs><marker id="arr" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 z" fill="#475569"/></marker></defs>'
        # Main backbone edges
        '<line x1="150" y1="95" x2="195" y2="95" stroke="#475569" stroke-width="1.5" marker-end="url(#arr)"/>'
        '<line x1="355" y1="95" x2="405" y2="95" stroke="#475569" stroke-width="1.5" marker-end="url(#arr)"/>'
        '<line x1="565" y1="95" x2="615" y2="95" stroke="#475569" stroke-width="1.5" marker-end="url(#arr)"/>'
        + _box(20, 72, 130, 46, "classify_query", f"route: {active_route or 'auto'}", bool(active_route))
        + _box(195, 16, 160, 40, "search_documents", "[DOC: file#pN]", "search_documents" in tools)
        + _box(195, 62, 160, 40, "query_database", "[SQL: table:pk]", "query_business_database" in tools)
        + _box(195, 108, 160, 40, "logs / emails / slack", "[LOG]/[EMAIL]/[SLACK]", bool(tools & {"search_logs", "search_emails", "search_slack"}))
        + _box(405, 72, 160, 46, "aggregate_analyze", "Dedup + Numeric Check", bool(active_route and active_route != "direct"))
        + _box(615, 72, 220, 46, "generate_final_answer", "Grounded 6-Part Synthesis", bool(active_route))
        + "</svg>"
    )
    st.markdown(svg, unsafe_allow_html=True)


def _render_orchestration_details(payload: dict[str, Any], expanded: bool = False) -> None:
    is_technical = st.session_state.get("ui_view_mode", "Business View") == "Technical View"
    route = payload.get("route", "unknown")
    route_reason = payload.get("route_explanation", "")
    tools_executed = payload.get("tools_executed", [])
    tool_status = payload.get("tool_status", {})
    evidence_records = payload.get("evidence_records", [])
    sql_details = payload.get("sql_details")
    doc_chunks = payload.get("doc_chunks", [])
    analysis = payload.get("analysis")
    errors = payload.get("errors", [])

    if is_technical:
        st.markdown(
            f"{status_pill(f'Route: {route}', 'blue')} "
            + status_pill(f"Tools: {', '.join(tools_executed) if tools_executed else 'direct (no tools)'}", "slate"),
            unsafe_allow_html=True,
        )
        if route_reason:
            st.caption(f"Classification rationale: {route_reason}")

    exp_label = (
        "LangGraph Routing, Tool Calls, SQL & Retrieval Metadata"
        if is_technical
        else "Supporting Sources & Detailed Execution Trace"
    )
    with st.expander(exp_label, expanded=(expanded and is_technical)):
        if not is_technical:
            st.caption(f"Sources consulted: {', '.join(tools_executed) if tools_executed else 'direct (no tools)'}")
        if tool_status and is_technical:
            st.markdown("**Tool Execution Status**")
            st.dataframe(
                pd.DataFrame([{"tool": k, "status": v} for k, v in tool_status.items()]),
                width="stretch",
                hide_index=True,
            )
        if errors:
            st.markdown("**Errors & Retries / Fallbacks**")
            for err in errors:
                st.warning(err)

        if evidence_records:
            st.markdown("**Retrieved Evidence Records**")
            for rec in evidence_records:
                ts = f" · `{rec['timestamp_utc']}` (UTC)" if rec.get("timestamp_utc") else ""
                with st.expander(f"[{rec['evidence_id']}] {rec['source_reference']}{ts}", expanded=False):
                    if is_technical and rec.get("metadata"):
                        st.json(rec["metadata"])
                    st.code(rec.get("content", "")[:1200], language="text")

        if sql_details and sql_details.get("sql"):
            with st.expander("Generated Read-Only SQL & Timing", expanded=is_technical):
                st.code(sql_details["sql"], language="sql")
                if sql_details.get("execution_ms") is not None:
                    st.caption(f"{sql_details.get('row_count', 0)} row(s) · {sql_details['execution_ms']} ms")
                if sql_details.get("rows"):
                    st.dataframe(pd.DataFrame(sql_details["rows"]), width="stretch", hide_index=True)

        if doc_chunks and is_technical:
            st.markdown("**Document Retrieval Metadata**")
            for ch in doc_chunks:
                p_txt = f"p.{ch['page']}" if ch.get("page") is not None else "no page"
                st.caption(f"• **{ch['source']}** ({p_txt}, `{ch['chunk_id']}`)")

        if analysis and (analysis.get("observations") or analysis.get("conflicts") or analysis.get("numeric_comparisons")):
            st.markdown("**Cross-Source Analysis**")
            for obs in analysis.get("observations", []):
                st.markdown(f"- {obs}")
            for conf in analysis.get("conflicts", []):
                st.warning(conf)
            if analysis.get("numeric_comparisons"):
                st.dataframe(pd.DataFrame(analysis["numeric_comparisons"]), width="stretch", hide_index=True)


def render_orchestrator_page(settings: Settings) -> None:
    """Render Tab 2: LangGraph Multi-Source Workflow visualizer and conversational Q&A."""
    is_technical = st.session_state.get("ui_view_mode", "Business View") == "Technical View"
    st.markdown('<div class="mwi-hero-title">LangGraph Five-Source Orchestrator</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="mwi-hero-sub">Selective multi-source question answering across enterprise documents, databases, logs, emails, and Slack.</div>',
        unsafe_allow_html=True,
    )

    latest_details = None
    for m in reversed(st.session_state.get("orchestrator_history", [])):
        if m.get("details"):
            latest_details = m["details"]
            break

    if is_technical:
        _render_langgraph_diagram(
            active_route=latest_details.get("route") if latest_details else None,
            active_tools=latest_details.get("tools_executed") if latest_details else None,
        )
    else:
        with st.expander("LangGraph Workflow Diagram", expanded=False):
            _render_langgraph_diagram(
                active_route=latest_details.get("route") if latest_details else None,
                active_tools=latest_details.get("tools_executed") if latest_details else None,
            )

    mode = st.radio(
        "Orchestrator Routing",
        ["Auto-select sources", "Manual source filter"],
        horizontal=True,
        key="orch_source_mode",
    )
    enabled_sources = None
    if mode == "Manual source filter":
        enabled_sources = st.multiselect(
            "Enabled sources",
            ["documents", "sql", "logs", "emails", "slack"],
            default=["documents", "sql", "logs", "emails", "slack"],
            key="orch_manual_sources",
        )

    for msg in st.session_state.get("orchestrator_history", []):
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("details"):
                _render_orchestration_details(msg["details"], expanded=False)

    orch_q = st.chat_input("Ask across MWI's documents, SQLite DB, logs, emails, or Slack...", key="orchestrator_chat_input")
    if orch_q:
        st.session_state.orchestrator_history.append({"role": "user", "content": orch_q})
        with st.chat_message("user"):
            st.markdown(orch_q)
        with st.chat_message("assistant"):
            store = get_store_or_error(show_ui_error=False)
            try:
                with st.spinner("Running LangGraph router & selected retrieval tools..."):
                    state = run_orchestrator(
                        orch_q,
                        settings,
                        vector_store=store,
                        enabled_sources=enabled_sources,
                    )
                st.markdown(state["final_response"])
                details = _serialize_orchestrator_state(state)
                if details.get("model_used") and details["model_used"] != settings.chat_model:
                    st.caption(f"Failover model used: `{details['model_used']}` (primary `{settings.chat_model}` unavailable).")
                _render_orchestration_details(details, expanded=True)
                st.session_state.orchestrator_history.append(
                    {"role": "assistant", "content": state["final_response"], "details": details}
                )
            except Exception as exc:
                st.error(f"Orchestration failed: {exc}")
