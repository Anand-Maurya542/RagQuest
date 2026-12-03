from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import streamlit as st

from src.chat_history import load_chat_session, load_recent_chats
from src.comms_logs import get_five_source_availability
from src.config import Settings
from src.sql_schema import inspect_business_schema
from src.sqlite_executor import get_sqlite_path, list_sqlite_tables
from src.vector_store import check_database_health


def init_session_state(settings: Settings | None = None) -> None:
    """Initialize consistent session-state keys and hydrate persisted chat sessions once per session."""
    defaults: dict[str, Any] = {
        "messages": [],
        "recent_chats": [],
        "active_chat_id": None,
        "pending_question": None,
        "orchestrator_history": [],
        "chat_history": [],
        "sql_history": [],
        "latest_investigation": None,
        "investigation_history": [],
        "m5_problem_input": "",
        "inv_source_mode": "Auto-select all available sources",
        "inv_source_checks": {
            "documents": True,
            "sql": True,
            "logs": True,
            "emails": True,
            "slack": True,
        },
        "orch_source_mode": "Auto-select sources",
        "orch_manual_sources": ["documents", "sql", "logs", "emails", "slack"],
        "ui_view_mode": "Business View",
        "active_investigation_job": None,
        "inv_last_error": None,
        "active_preset_idx": None,
        "active_preset_text": "",
        "inv_max_iter": 5,
        "inv_rate_sleep": True,
        "enable_query_cache": os.getenv("DISABLE_QUERY_CACHE", "").strip() != "1",
        "redact_pii": os.getenv("REDACT_PII", "").strip() == "1",
        "debug_retrieval": os.getenv("DEBUG_RETRIEVAL", "").strip() == "1",
        "selected_citation_key": None,
        "show_gap_closure_plan": False,
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val

    if not st.session_state.get("_chat_history_hydrated"):
        st.session_state["_chat_history_hydrated"] = True
        try:
            persisted = load_recent_chats(limit=20, settings=settings)
            if persisted and not st.session_state.get("recent_chats"):
                st.session_state["recent_chats"] = persisted
            qp_chat_id = None
            try:
                qp_chat_id = st.query_params.get("chat")
            except Exception:
                qp_chat_id = None
            if qp_chat_id and not st.session_state.get("messages"):
                restored = load_chat_session(str(qp_chat_id), settings=settings)
                if restored and restored.get("messages"):
                    st.session_state["active_chat_id"] = restored["id"]
                    st.session_state["messages"] = [dict(m) for m in restored["messages"]]
        except Exception:
            pass


def gather_live_system_status(settings: Settings) -> dict[str, Any]:
    """Collect real health metrics across pgvector, PostgreSQL biz, SQLite, and MWI data directories."""
    pg_health: dict[str, Any] = {
        "connected": False,
        "pgvector_enabled": False,
        "document_count": 0,
        "chunk_count": 0,
        "sources": [],
        "error": None,
    }
    try:
        raw = check_database_health(settings)
        pg_health.update(
            {
                "connected": True,
                "pgvector_enabled": bool(raw.get("pgvector_enabled")),
                "document_count": int(raw.get("document_count", 0)),
                "chunk_count": int(raw.get("chunk_count", 0)),
                "sources": list(raw.get("sources", [])),
                "table_exists": bool(raw.get("table_exists", False)),
                "vector_dimension": raw.get("vector_dimension"),
            }
        )
    except Exception as exc:
        pg_health["error"] = str(exc)

    biz_tables = []
    biz_error = None
    try:
        biz_tables = inspect_business_schema(settings, sample_limit=1)
    except Exception as exc:
        biz_error = str(exc)

    sqlite_path = get_sqlite_path(settings)
    sqlite_tables = list_sqlite_tables(sqlite_path) if sqlite_path.exists() else []

    five_avail: dict[str, Any] = {}
    five_err = None
    try:
        five_avail = get_five_source_availability(settings)
    except Exception as exc:
        five_err = str(exc)

    doc_av = five_avail.get("documents", {})
    sql_av = five_avail.get("sqlite", {})
    log_av = five_avail.get("logs", {})
    email_av = five_avail.get("emails", {})
    slack_av = five_avail.get("slack", {})

    # Clear source statuses: Connected | Degraded | Not yet indexed | Unavailable
    if pg_health["connected"] and pg_health["chunk_count"] > 0:
        docs_status = ("Connected", "green")
    elif doc_av.get("files_in_folder", 0) > 0 and not pg_health["connected"]:
        docs_status = ("Degraded", "amber")
    elif pg_health["connected"] and doc_av.get("files_in_folder", 0) == 0 and pg_health["chunk_count"] == 0:
        docs_status = ("Not yet indexed", "amber")
    elif doc_av.get("files_in_folder", 0) > 0:
        docs_status = ("Not yet indexed", "amber")
    else:
        docs_status = ("Unavailable", "red")

    has_sqlite = bool(sql_av.get("available"))
    has_pg_biz = len(biz_tables) > 0
    if has_sqlite and (pg_health["connected"] or has_pg_biz):
        sql_status = ("Connected", "green")
    elif has_sqlite or has_pg_biz:
        sql_status = ("Degraded", "amber")
    else:
        sql_status = ("Unavailable", "red")

    logs_status = ("Connected", "green") if log_av.get("available") else ("Unavailable", "red")
    emails_status = ("Connected", "green") if email_av.get("available") else ("Unavailable", "red")
    slack_status = ("Connected", "green") if slack_av.get("available") else ("Unavailable", "red")

    sources_info = {
        "documents": {
            "available": bool(pg_health["chunk_count"] > 0 or doc_av.get("available")),
            "status": docs_status[0],
            "tone": docs_status[1],
            "metric": f"{pg_health['document_count'] or doc_av.get('files_in_folder', 0)} docs · {pg_health['chunk_count'] or doc_av.get('chunks', 0)} chunks",
        },
        "sql": {
            "available": bool(has_sqlite or has_pg_biz),
            "status": sql_status[0],
            "tone": sql_status[1],
            "metric": f"{len(sqlite_tables) or len(biz_tables)} tables · {sql_av.get('rows', sum(t.row_count for t in biz_tables)):,} rows",
        },
        "logs": {
            "available": bool(log_av.get("available")),
            "status": logs_status[0],
            "tone": logs_status[1],
            "metric": f"{log_av.get('files', 0)} files · {log_av.get('records', 0):,} lines",
        },
        "emails": {
            "available": bool(email_av.get("available")),
            "status": emails_status[0],
            "tone": emails_status[1],
            "metric": f"{email_av.get('emails', 0)} emails · {email_av.get('attachments', 0)} attach",
        },
        "slack": {
            "available": bool(slack_av.get("available")),
            "status": slack_status[0],
            "tone": slack_status[1],
            "metric": f"{slack_av.get('messages', 0)} msgs · {slack_av.get('channels', 0)} ch",
        },
    }

    ready_count = sum(1 for v in sources_info.values() if v["available"])
    if pg_health["connected"] and ready_count == 5:
        overall_health = ("Connected", "green")
    elif ready_count >= 1:
        overall_health = ("Degraded", "amber")
    else:
        overall_health = ("Unavailable", "red")

    return {
        "overall_health": overall_health,
        "ready_sources_count": ready_count,
        "sources": sources_info,
        "pg_health": pg_health,
        "biz_tables": biz_tables,
        "biz_error": biz_error,
        "sqlite_tables": sqlite_tables,
        "sqlite_rows": int(sql_av.get("rows", 0)),
        "five_error": five_err,
    }


def record_investigation_run(inv_state: dict[str, Any]) -> None:
    """Save compact metadata of completed session investigations for quick reloading."""
    inv_id = inv_state.get("investigation_id")
    if not inv_id:
        return
    history: list[dict[str, Any]] = st.session_state.setdefault("investigation_history", [])
    history = [h for h in history if h.get("investigation_id") != inv_id]
    history.insert(
        0,
        {
            "investigation_id": inv_id,
            "problem": inv_state.get("problem", ""),
            "completion_status": inv_state.get("completion_status", "Unknown"),
            "finding_count": len(inv_state.get("verified_findings", [])),
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "state": inv_state,
        },
    )
    st.session_state["investigation_history"] = history[:8]


def format_relative_time(iso_ts: str | None) -> str:
    """Format an ISO-8601 UTC timestamp into compact relative elapsed time."""
    if not iso_ts:
        return "just now"
    try:
        dt = datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
        delta_s = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
        if delta_s < 45:
            return "just now"
        if delta_s < 3600:
            return f"{delta_s // 60}m ago"
        if delta_s < 86400:
            return f"{delta_s // 3600}h ago"
        return f"{delta_s // 86400}d ago"
    except Exception:
        return "recent"
