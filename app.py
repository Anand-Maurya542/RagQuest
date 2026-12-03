from __future__ import annotations

import html
import json
import uuid
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from frontend.pages.helpers import (
    get_store_or_error,
    index_documents_folder,
    index_uploaded_files,
)
from frontend.state import gather_live_system_status, init_session_state
from frontend.styles.theme import (
    SOURCE_TONE_MAP,
    SOURCE_UI_GROUPS,
    THEME_COLORS,
    inject_enterprise_theme,
    lucide_svg,
    render_html_block,
    status_pill,
)
from src.chat_assistant import (
    _collect_limitations,
    build_answer_prompt,
    build_structured_sources,
    clear_query_cache,
    export_chat_markdown,
    format_answer_markdown,
    format_conversation_history,
    format_evidence_chunks,
    format_retrieval_debug_report,
    generate_followup_suggestions,
    get_query_cache_stats,
    log_answer_feedback,
    query_cache_scope,
    resolve_citations_in_text,
    retrieve_evidence_for_question,
    split_answer_and_evidence,
    stream_formatted_answer,
)
from src.chat_history import clear_all_chats, delete_chat_session, save_chat_session
from src.config import get_settings
from src.privacy import redact_pii, redact_sources

# Clickable starter questions rendered in the empty chat state (first two fixed for regression verification).
_EXAMPLE_QUESTIONS: tuple[str, ...] = (
    "Which creator received a major Q3 payout despite failing mandatory onboarding requirements? How much was paid, and who approved it?",
    "Which cloud storage bucket caused the PII and SDK exposure? What files were inside it, and which security standard did it violate?",
    "Did creator suspensions or DMCA copyright strikes disrupt RTMP streaming reliability or payouts?",
    "Were EMP-119's fraud overrides properly authorized, and is AG-09 gifting linked to creator payouts?",
    "Why were payment transactions failing on 2026-11-14, and how did internal alerts relate to RTMP stability?",
)

st.set_page_config(
    page_title="MWI Intelligence",
    page_icon=":material/radar:",
    layout="centered",
    initial_sidebar_state="expanded",
)

inject_enterprise_theme()

try:
    settings = get_settings()
except Exception as exc:
    st.error(str(exc))
    st.info("Copy `.env.example` to `.env`, set `GOOGLE_API_KEY` (or `GEMINI_API_KEY`), and restart Streamlit.")
    st.stop()

init_session_state(settings=settings)
sys_status = gather_live_system_status(settings)


def _ensure_active_chat_id() -> str:
    if not st.session_state.get("active_chat_id"):
        st.session_state["active_chat_id"] = uuid.uuid4().hex[:8]
    return str(st.session_state["active_chat_id"])


def _sync_active_chat_to_sidebar_history() -> None:
    """Save the active conversation into session_state['recent_chats'] and SQLite chat history."""
    msgs: list[dict[str, Any]] = st.session_state.get("messages") or []
    first_user = next((str(m.get("content") or "").strip() for m in msgs if m.get("role") == "user"), "")
    if not first_user:
        return
    chat_id = _ensure_active_chat_id()
    raw_title = " ".join(first_user.split())
    title = (raw_title[:37] + "...") if len(raw_title) > 40 else raw_title
    saved_msgs = [dict(m) for m in msgs]
    entry = {"id": chat_id, "title": title, "messages": saved_msgs}

    recent: list[dict[str, Any]] = list(st.session_state.get("recent_chats") or [])
    recent = [c for c in recent if c.get("id") != chat_id]
    recent.insert(0, entry)
    st.session_state["recent_chats"] = recent[:20]

    try:
        save_chat_session(chat_id, title, saved_msgs, settings=settings, max_chats=30)
        st.query_params["chat"] = chat_id
    except Exception:
        pass


_TYPE_ICON_MAP: dict[str, tuple[str, str]] = {
    stype: (label, icon) for stype, label, icon in SOURCE_UI_GROUPS
}


def _render_dialog_contents(cite_item: dict[str, Any]) -> None:
    """Render structured source metadata, timestamp, verbatim excerpt(s), and copy control."""
    ctype = str(cite_item.get("type") or "doc")
    label, icon_name = _TYPE_ICON_MAP.get(ctype, ("Source", "file-text"))
    tone = SOURCE_TONE_MAP.get(ctype, "neutral")
    verified = bool(cite_item.get("verified"))
    matched = list(cite_item.get("matched_sources") or [])
    missing_ids = list(cite_item.get("missing_ids") or [])

    status_badge = (
        status_pill("Verified source", "green")
        if verified
        else status_pill("Unverified citation", "amber", tooltip="Mentioned in the answer but not found in retrieved evidence.")
    )
    render_html_block(
        f"""
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.5rem;margin-bottom:0.6rem;">
            <div style="display:flex;align-items:center;gap:0.45rem;font-weight:650;font-size:0.98rem;color:{THEME_COLORS["text"]};">
                <span>{lucide_svg(icon_name, size=17, color=THEME_COLORS["accent"])}</span>
                <span>{html.escape(label)} · {html.escape(str(cite_item.get("label") or ""))}</span>
            </div>
            {status_badge}
        </div>
        """
    )

    if not verified or not matched:
        st.warning("Mentioned in the answer but not found in retrieved evidence.")
        if missing_ids:
            st.caption("Missing ID(s): " + ", ".join(f"`{mid}`" for mid in missing_ids))
        return

    if missing_ids:
        st.caption("Some items in this range were not in the retrieved set: " + ", ".join(f"`{mid}`" for mid in missing_ids))

    combined_excerpt = "\n\n---\n\n".join(
        f"[{src.get('id')}] {src.get('excerpt') or ''}".strip() for src in matched
    )
    if st.button("Copy excerpt", key="dialog_copy_excerpt_btn", type="secondary"):
        payload = json.dumps(combined_excerpt)
        components.html(
            f"<script>navigator.clipboard && navigator.clipboard.writeText({payload}).catch(()=>{{}});</script>",
            height=0,
        )
        st.toast("Excerpt copied to clipboard.")

    for src in matched:
        ts_txt = src.get("timestamp") or "Timestamp unavailable"
        render_html_block(
            f"""
            <div class="mwi-card" style="padding:0.65rem 0.85rem;margin-bottom:0.45rem;">
                <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.35rem;">
                    <span>{status_pill(str(src.get("id") or ""), tone)} <b>{html.escape(str(src.get("title") or ""))}</b></span>
                    <span style="font-size:0.76rem;color:{THEME_COLORS["muted"]};">{html.escape(str(ts_txt))}</span>
                </div>
            </div>
            """
        )
        meta = src.get("meta") or {}
        meta_lines: list[str] = []
        for k, klabel in (
            ("sender", "Sender"),
            ("recipients", "Recipients"),
            ("thread_id", "Thread"),
            ("channel", "Channel"),
            ("author", "Author"),
            ("emp_id", "Employee"),
            ("table", "Table"),
            ("file", "File"),
            ("page", "Page"),
            ("section", "Section"),
            ("lines", "Line"),
            ("event_type", "Event"),
            ("actor_ip", "Actor IP"),
            ("resource", "Resource"),
        ):
            val = meta.get(k)
            if val is not None and val != "" and val != []:
                meta_lines.append(f"**{klabel}:** `{val}`")
        if meta.get("columns"):
            cols_txt = ", ".join(f"`{ck}={cv}`" for ck, cv in meta["columns"].items())
            meta_lines.append(f"**Row values:** {cols_txt}")
        if meta_lines:
            st.markdown(" · ".join(meta_lines))
        st.code(str(src.get("excerpt") or ""), language="text")


if hasattr(st, "dialog"):

    @st.dialog("Source Evidence", width="large")
    def _citation_modal(cite_item: dict[str, Any]) -> None:
        _render_dialog_contents(cite_item)
else:
    _citation_modal = None


def _open_citation_dialog(cite_item: dict[str, Any], mask_pii: bool = False) -> None:
    """Open st.dialog (with inline expander fallback if unavailable) showing source details."""
    item_to_show = dict(cite_item)
    if mask_pii and item_to_show.get("matched_sources"):
        item_to_show["matched_sources"] = redact_sources(list(item_to_show["matched_sources"]))
    if _citation_modal is not None:
        _citation_modal(item_to_show)
    else:
        with st.expander(f"Source inspection · {item_to_show.get('label', '')}", expanded=True):
            _render_dialog_contents(item_to_show)


def _render_chip_grid(
    cites: list[dict[str, Any]],
    key_prefix: str,
    cols_per_row: int = 4,
    mask_pii: bool = False,
) -> None:
    """Render compact, flex-wrapping, WCAG AA color-coded citation chips with dashed amber unverified style."""
    with st.container(horizontal=True, gap="small"):
        for idx, chip in enumerate(cites):
            verified = bool(chip.get("verified"))
            tone = SOURCE_TONE_MAP.get(str(chip.get("type") or ""), "neutral")
            marker_cls = f"mwi-chip-{tone}" if verified else "mwi-chip-unverified"
            help_txt = (
                f"Inspect source {chip['label']}"
                if verified
                else "Mentioned in the answer but not found in retrieved evidence."
            )
            lbl = chip["label"] if verified else f"⚠ {chip['label']}"
            render_html_block(f'<span class="{marker_cls}"></span>')
            if st.button(lbl, key=f"{key_prefix}_{idx}", help=help_txt):
                _open_citation_dialog(chip, mask_pii=mask_pii)


def _render_citation_chips(
    answer_text: str,
    sources: list[dict[str, Any]],
    msg_idx: int,
    mask_pii: bool = False,
) -> None:
    """Render grouped clickable citation chips (Docs, Database, Emails, Slack, Logs) with +N more toggle."""
    resolved = resolve_citations_in_text(answer_text, sources)
    if not resolved:
        return

    show_all = bool(st.session_state.get(f"cites_expanded_{msg_idx}", False))
    visible = resolved if show_all else resolved[:6]

    for ctype, group_label, icon_name in SOURCE_UI_GROUPS:
        group_chips = [c for c in visible if c.get("type") == ctype]
        if not group_chips:
            continue
        render_html_block(
            f'<div class="mwi-chip-group-label">{lucide_svg(icon_name, size=12, color=THEME_COLORS["muted"])} {html.escape(group_label)}</div>'
        )
        _render_chip_grid(group_chips, key_prefix=f"ans_chip_{msg_idx}_{ctype}", mask_pii=mask_pii)

    if len(resolved) > 6:
        toggle_label = f"+{len(resolved) - 6} more" if not show_all else "Show fewer"
        if st.button(toggle_label, key=f"cites_toggle_{msg_idx}", type="secondary"):
            st.session_state[f"cites_expanded_{msg_idx}"] = not show_all
            st.rerun()


def _render_limitations_note(limitations: list[str]) -> None:
    """Display a compact amber warning with details tucked inside a collapsed expander."""
    if not limitations:
        return
    render_html_block('<div class="mwi-amber-note">Some data was unavailable</div>')
    with st.expander("Details", expanded=False):
        for note in limitations:
            st.caption(f"- {note}")


def _render_assistant_body(
    raw_answer: str,
    sources: list[dict[str, Any]] | None = None,
    msg_idx: int = 0,
    mask_pii: bool = False,
) -> None:
    """Render Answer visibly above a divider, and collapse Supporting Evidence with inline clickable source IDs."""
    answer_body, evidence_body, ev_count = split_answer_and_evidence(raw_answer)
    ans_display = redact_pii(answer_body or raw_answer) if mask_pii else (answer_body or raw_answer)
    ev_display = redact_pii(evidence_body) if (mask_pii and evidence_body) else evidence_body

    render_html_block('<div class="mwi-section-label">Answer</div>')
    st.markdown(format_answer_markdown(ans_display))

    if evidence_body:
        render_html_block('<hr class="mwi-section-divider" />')
        render_html_block('<div class="mwi-section-label">Supporting Evidence</div>')
        ev_title = f"Evidence · {ev_count} source types"
        with st.expander(ev_title, expanded=False):
            # Resolve clickable IDs before optional PII masking so citations remain interactive.
            ev_cites = resolve_citations_in_text(evidence_body, sources or [])
            st.markdown(format_answer_markdown(ev_display))
            if ev_cites:
                _render_chip_grid(ev_cites, key_prefix=f"ev_chip_{msg_idx}", cols_per_row=4, mask_pii=mask_pii)


def _find_preceding_user_question(messages: list[dict[str, Any]], assistant_idx: int) -> str:
    for i in range(assistant_idx - 1, -1, -1):
        if messages[i].get("role") == "user":
            return str(messages[i].get("content") or "")
    return ""


def _render_message_actions(
    msg_idx: int,
    msg: dict[str, Any],
    messages: list[dict[str, Any]],
    mask_pii: bool = False,
) -> None:
    """Render Copy, Regenerate, and Thumbs Up/Down controls under an assistant message."""
    raw_content = str(msg.get("content") or "")
    copy_content = redact_pii(raw_content) if mask_pii else raw_content
    user_q = _find_preceding_user_question(messages, msg_idx)
    rating_saved = msg.get("feedback_rating")

    with st.container(horizontal=True, gap="small"):
        if st.button("Copy", key=f"copy_btn_{msg_idx}", type="secondary"):
            st.session_state[f"show_copy_{msg_idx}"] = not st.session_state.get(f"show_copy_{msg_idx}", False)
            st.session_state[f"trigger_clipboard_{msg_idx}"] = True
        if user_q and st.button("Regenerate", key=f"regen_btn_{msg_idx}", type="secondary"):
            del messages[max(0, msg_idx - 1) :]
            _sync_active_chat_to_sidebar_history()
            st.session_state["pending_question"] = user_q
            st.rerun()
        up_label = "✓ 👍" if rating_saved == "up" else "👍"
        if st.button(up_label, key=f"fb_up_{msg_idx}", type="secondary", help="Helpful answer"):
            log_answer_feedback(user_q, raw_content, "up")
            msg["feedback_rating"] = "up"
            _sync_active_chat_to_sidebar_history()
            st.rerun()
        down_label = "✓ 👎" if rating_saved == "down" else "👎"
        if st.button(down_label, key=f"fb_down_{msg_idx}", type="secondary", help="Needs improvement"):
            log_answer_feedback(user_q, raw_content, "down")
            msg["feedback_rating"] = "down"
            _sync_active_chat_to_sidebar_history()
            st.rerun()

    if st.session_state.pop(f"trigger_clipboard_{msg_idx}", False):
        st.session_state["_pending_clipboard_text"] = copy_content
    if st.session_state.get(f"show_copy_{msg_idx}"):
        st.code(copy_content, language="markdown")


def _render_followup_chips(msg_idx: int, msg: dict[str, Any]) -> None:
    """Render 2-3 clickable follow-up suggestion chips on separate lines beneath an assistant response."""
    followups = list(msg.get("followups") or [])
    if not followups:
        return
    st.caption("Suggested follow-ups:")
    for fidx, ftext in enumerate(followups):
        if st.button(ftext, key=f"followup_chip_{msg_idx}_{fidx}", type="secondary"):
            st.session_state["pending_question"] = ftext
            st.rerun()


def _format_upload_feedback(results: list[Any], errors: list[str]) -> list[tuple[str, str]]:
    """Build concise status entries ((level, message)) for document indexing outcomes."""
    notes: list[tuple[str, str]] = []
    for res in results:
        if res.status in ("indexed", "replaced"):
            verb = "Indexed" if res.status == "indexed" else "Updated"
            notes.append(("success", f"{verb} `{res.source}` ({res.chunk_count} chunks)"))
        elif res.status == "skipped_unchanged":
            notes.append(("info", f"Skipped `{res.source}` (already indexed)"))
        else:
            notes.append(("warning", f"Skipped `{res.source}`: no selectable text"))
        for warn in res.warnings:
            notes.append(("warning", warn))
    for err in errors:
        notes.append(("error", err))
    return notes


def _render_upload_feedback(notes: list[tuple[str, str]] | None) -> None:
    if not notes:
        return
    for level, text in notes:
        if level == "success":
            st.success(text)
        elif level == "info":
            st.info(text)
        elif level == "warning":
            st.warning(text)
        else:
            st.error(text)


def _render_minimal_sidebar() -> None:
    """Render sidebar in compact order: brand + status pill, New chat, stats, Recent chats, Upload, Settings."""
    ready_cnt = int(sys_status.get("ready_sources_count", 0))
    health_tone = "green" if ready_cnt == 5 else ("amber" if ready_cnt >= 1 else "red")
    per_source_tip = " | ".join(
        f"{k.title()}: {v['status']}" for k, v in (sys_status.get("sources") or {}).items()
    )

    with st.sidebar:
        render_html_block(
            f"""
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;margin-bottom:0.5rem;">
                <div style="display:flex;align-items:center;gap:0.45rem;font-weight:650;font-size:0.98rem;color:{THEME_COLORS["text"]};">
                    <span>{lucide_svg("shield", size=17, color=THEME_COLORS["accent"])}</span>
                    <span>MWI Intelligence</span>
                </div>
                {status_pill(f"{ready_cnt}/5 sources connected", health_tone, tooltip=per_source_tip)}
            </div>
            """
        )

        if st.button("New chat", key="new_chat_btn", width="stretch", type="secondary"):
            _sync_active_chat_to_sidebar_history()
            st.session_state["messages"] = []
            st.session_state["active_chat_id"] = uuid.uuid4().hex[:8]
            st.session_state["pending_question"] = None
            try:
                st.query_params.pop("chat", None)
            except Exception:
                pass
            st.rerun()

        # Compact inventory counts shown right below New chat.
        pg = sys_status.get("pg_health") or {}
        doc_val = pg.get("document_count", 0)
        if not pg.get("connected"):
            doc_metric = str((sys_status.get("sources") or {}).get("documents", {}).get("metric", "0 docs"))
            doc_val = doc_metric.split(" docs")[0]
        chunk_val = pg.get("chunk_count", 0)
        tbl_val = len(sys_status.get("sqlite_tables") or []) or len(sys_status.get("biz_tables") or [])

        c1, c2, c3 = st.columns(3)
        c1.metric("Docs", str(doc_val))
        c2.metric("Chunks", str(chunk_val))
        c3.metric("Tables", str(tbl_val))

        recent_chats: list[dict[str, Any]] = list(st.session_state.get("recent_chats") or [])
        if recent_chats:
            st.caption("Recent chats")
            # Scroll cleanly only when many saved chats exist so short lists have no empty gap.
            recent_box = st.container(height=240, border=False) if len(recent_chats) > 5 else st.container(border=False)
            with recent_box:
                for chat in recent_chats:
                    cid = str(chat.get("id") or "")
                    title = str(chat.get("title") or "Untitled chat")
                    col_open, col_del = st.columns([5, 1], gap="small")
                    with col_open:
                        if st.button(title, key=f"recent_chat_{cid}", width="stretch"):
                            st.session_state["active_chat_id"] = cid
                            st.session_state["messages"] = [dict(m) for m in (chat.get("messages") or [])]
                            st.session_state["pending_question"] = None
                            try:
                                st.query_params["chat"] = cid
                            except Exception:
                                pass
                            st.rerun()
                    with col_del:
                        if st.button("✕", key=f"del_chat_{cid}", help="Delete saved chat"):
                            delete_chat_session(cid, settings=settings)
                            st.session_state["recent_chats"] = [
                                c for c in recent_chats if str(c.get("id") or "") != cid
                            ]
                            if st.session_state.get("active_chat_id") == cid:
                                st.session_state["messages"] = []
                                st.session_state["active_chat_id"] = uuid.uuid4().hex[:8]
                                try:
                                    st.query_params.pop("chat", None)
                                except Exception:
                                    pass
                            st.rerun()

        if st.session_state.get("messages"):
            mask_export = bool(st.session_state.get("redact_pii", False))
            st.download_button(
                "Export chat (.md)",
                data=export_chat_markdown(st.session_state["messages"], mask_pii=mask_export),
                file_name=f"mwi_chat_{st.session_state.get('active_chat_id') or 'session'}.md",
                mime="text/markdown",
                key="export_chat_md_btn",
                width="stretch",
            )

        sidebar_upload_notes = st.session_state.pop("_sidebar_upload_feedback", None)
        with st.expander(
            "Upload documents",
            icon=":material/upload_file:",
            expanded=bool(sidebar_upload_notes),
        ):
            uploaded_docs = st.file_uploader(
                "PDF, DOCX, TXT, or MD",
                type=["pdf", "docx", "txt", "md"],
                accept_multiple_files=True,
                key="sidebar_doc_uploader",
            )
            if st.button(
                "Index uploaded files",
                key="index_uploaded_docs_btn",
                type="primary",
                disabled=not uploaded_docs,
                width="stretch",
            ):
                with st.spinner("Indexing uploaded file(s)..."):
                    res_list, errs = index_uploaded_files(list(uploaded_docs), settings)
                st.session_state["_sidebar_upload_feedback"] = _format_upload_feedback(res_list, errs)
                st.rerun()
            if st.button(
                "Re-index data/documents",
                key="reindex_docs_dir_btn",
                type="secondary",
                width="stretch",
            ):
                with st.spinner("Scanning data/documents..."):
                    res_list, errs = index_documents_folder(settings)
                st.session_state["_sidebar_upload_feedback"] = _format_upload_feedback(res_list, errs)
                st.rerun()
            _render_upload_feedback(sidebar_upload_notes)

        with st.expander("Settings", icon=":material/settings:", expanded=False):
            st.number_input(
                "Max iterations",
                min_value=1,
                max_value=6,
                step=1,
                key="inv_max_iter",
            )
            st.checkbox(
                "Wait & retry on Gemini 429 limits",
                key="inv_rate_sleep",
            )
            st.checkbox(
                "Cache repeated queries",
                key="enable_query_cache",
                help="Caches retrieval results and answers across identical turns (auto-cleared on document uploads).",
            )
            st.checkbox(
                "Mask PII (emails, IPs, PAN, phone)",
                key="redact_pii",
                help="Redacts emails, IPv4 addresses, PAN IDs, phones, and account numbers in UI, dialogs, copy, and exports.",
            )
            st.checkbox(
                "Debug retrieval logging",
                key="debug_retrieval",
                help="Logs retrieved chunks (source type, ID, score, snippet) and prompt length.",
            )
            q_stats = get_query_cache_stats()
            st.caption(
                f"Query cache: {q_stats['retrieval_hits'] + q_stats['answer_hits']} hits · "
                f"{q_stats['retrieval_entries']} retrieval / {q_stats['answer_entries']} answer entries"
            )
            if st.button("Clear query cache", key="clear_cache_btn", type="secondary", width="stretch"):
                clear_query_cache()
                st.toast("Query cache cleared.")
            if recent_chats and st.button("Clear all saved chats", key="clear_chats_btn", type="secondary", width="stretch"):
                clear_all_chats(settings=settings)
                st.session_state["recent_chats"] = []
                st.session_state["messages"] = []
                st.session_state["active_chat_id"] = uuid.uuid4().hex[:8]
                try:
                    st.query_params.pop("chat", None)
                except Exception:
                    pass
                st.rerun()


def _render_empty_state() -> None:
    """Show welcome copy and clickable example prompt chips when chat history is empty."""
    render_html_block(
        f"""
        <div class="mwi-card" style="margin-bottom:0.85rem;">
            <div style="font-size:1.05rem;font-weight:650;color:{THEME_COLORS["text"]};margin-bottom:0.25rem;">
                Welcome to MWI Intelligence
            </div>
            <div style="font-size:0.86rem;color:{THEME_COLORS["muted"]};">
                Ask any business, financial, compliance, or incident question across MWI's documents, SQLite database, logs, emails, and Slack.
            </div>
        </div>
        """
    )
    st.caption("Try an example question:")
    for idx, q_text in enumerate(_EXAMPLE_QUESTIONS):
        if st.button(q_text, key=f"example_chip_{idx}", width="stretch"):
            st.session_state["pending_question"] = q_text
            st.rerun()


def _friendly_error_message(exc: Exception) -> str:
    msg = str(exc).lower()
    if "429" in msg or "rate limit" in msg or "quota" in msg or "resource_exhausted" in msg:
        return "Gemini rate limit (429) reached while generating the answer. Please wait a moment and click Retry."
    if "503" in msg or "unavailable" in msg or "high demand" in msg:
        return "The AI model is temporarily unavailable (503). Click Retry to try again."
    return f"Could not complete this request due to a backend error: {exc}"


_render_minimal_sidebar()

messages: list[dict[str, Any]] = st.session_state["messages"]
queued_prompt = st.session_state.pop("pending_question", None)

chat_container = st.container()
chat_input_val = st.chat_input(
    "Ask MWI Intelligence a question...",
    accept_file="multiple",
    file_type=["pdf", "docx", "txt", "md"],
    max_upload_size=settings.max_upload_mb,
)
attached_files = list(getattr(chat_input_val, "files", []) or [])
chat_input_prompt = str(getattr(chat_input_val, "text", chat_input_val) or "").strip() if chat_input_val else ""

if attached_files:
    with st.spinner("Indexing attached document(s)..."):
        up_res, up_errs = index_uploaded_files(attached_files, settings)
    st.session_state["_chat_upload_feedback"] = _format_upload_feedback(up_res, up_errs)
    if not chat_input_prompt:
        st.rerun()

new_question = queued_prompt or chat_input_prompt

with chat_container:
    _render_upload_feedback(st.session_state.pop("_chat_upload_feedback", None))
    if not messages and not new_question:
        _render_empty_state()

    mask_pii_flag = bool(st.session_state.get("redact_pii", False))

    for idx, msg in enumerate(messages):
        role = msg["role"]
        avatar_icon = ":material/person:" if role == "user" else ":material/radar:"
        with st.chat_message(role, avatar=avatar_icon):
            if role == "user":
                render_html_block('<span class="mwi-user-marker"></span>')
                user_text = redact_pii(str(msg["content"])) if mask_pii_flag else msg["content"]
                st.markdown(user_text)
            elif msg.get("is_error"):
                st.warning(msg["content"])
                failed_q = msg.get("failed_question")
                if failed_q and st.button("Retry", key=f"retry_btn_{idx}", type="primary"):
                    if idx == len(messages) - 1 and idx >= 1 and messages[idx - 1].get("role") == "user":
                        del messages[idx - 1 : idx + 1]
                    st.session_state["pending_question"] = failed_q
                    st.rerun()
            else:
                msg_sources = msg.get("sources") or []
                _render_assistant_body(msg["content"], sources=msg_sources, msg_idx=idx, mask_pii=mask_pii_flag)
                _render_citation_chips(msg["content"], msg_sources, idx, mask_pii=mask_pii_flag)
                _render_limitations_note(msg.get("limitations") or [])
                _render_message_actions(idx, msg, messages, mask_pii=mask_pii_flag)
                _render_followup_chips(idx, msg)
                if msg.get("debug_report") and bool(st.session_state.get("debug_retrieval", False)):
                    with st.expander("Debug · Retrieval Chunks & Prompt Length", expanded=False):
                        dbg_txt = redact_pii(msg["debug_report"]) if mask_pii_flag else msg["debug_report"]
                        st.code(dbg_txt, language="text")

    if new_question:
        clean_q = str(new_question).strip()
        if clean_q:
            prior_history = [m for m in messages if not m.get("is_error")][-8:]
            _ensure_active_chat_id()

            messages.append({"role": "user", "content": clean_q, "sources": []})
            with st.chat_message("user", avatar=":material/person:"):
                render_html_block('<span class="mwi-user-marker"></span>')
                st.markdown(redact_pii(clean_q) if mask_pii_flag else clean_q)

            with st.chat_message("assistant", avatar=":material/radar:"):
                store = get_store_or_error(show_ui_error=False)
                enable_sleep = bool(st.session_state.get("inv_rate_sleep", True))
                debug_ret = bool(st.session_state.get("debug_retrieval", False))
                use_cache = bool(st.session_state.get("enable_query_cache", True))
                live_slot = st.empty()
                try:
                    with live_slot.container(), query_cache_scope(use_cache):
                        with st.spinner("Searching sources..."):
                            retrieved_state = retrieve_evidence_for_question(
                                clean_q,
                                settings,
                                history=prior_history,
                                vector_store=store,
                            )
                        answer_text = str(
                            st.write_stream(
                                stream_formatted_answer(
                                    clean_q,
                                    retrieved_state,
                                    settings,
                                    history=prior_history,
                                    enable_rate_limit_sleep=enable_sleep,
                                    temperature=0.1,
                                    debug_retrieval=debug_ret,
                                )
                            )
                        ).strip()
                    if not answer_text:
                        raise RuntimeError("Model returned an empty answer.")

                    structured_sources = build_structured_sources(
                        retrieved_state.get("evidence_records", []),
                        sql_result=retrieved_state.get("sql_result"),
                    )
                    limitations = _collect_limitations(retrieved_state, answer_text)
                    followups = generate_followup_suggestions(clean_q, answer_text, settings, temperature=0.3)
                    debug_report = None
                    if debug_ret:
                        ev_str = format_evidence_chunks(
                            retrieved_state.get("evidence_records", []),
                            sql_result=retrieved_state.get("sql_result"),
                        )
                        prompt_str = build_answer_prompt(clean_q, ev_str, format_conversation_history(prior_history))
                        debug_report = format_retrieval_debug_report(
                            clean_q,
                            retrieved_state.get("evidence_records", []),
                            len(prompt_str),
                        )

                    new_msg: dict[str, Any] = {
                        "role": "assistant",
                        "content": answer_text,
                        "sources": structured_sources,
                        "limitations": limitations,
                        "followups": followups,
                        "debug_report": debug_report,
                    }
                    messages.append(new_msg)
                    _sync_active_chat_to_sidebar_history()

                    # Clear live streaming slot and rerun cleanly so one canonical history pass renders the full card unclipped.
                    live_slot.empty()
                    st.rerun()
                except Exception as exc:
                    live_slot.empty()
                    friendly = _friendly_error_message(exc)
                    st.warning(friendly)
                    err_idx = len(messages)
                    messages.append(
                        {
                            "role": "assistant",
                            "content": friendly,
                            "sources": [],
                            "is_error": True,
                            "failed_question": clean_q,
                        }
                    )
                    _sync_active_chat_to_sidebar_history()
                    if st.button("Retry", key=f"retry_btn_{err_idx}", type="primary"):
                        if err_idx == len(messages) - 1 and err_idx >= 1 and messages[err_idx - 1].get("role") == "user":
                            del messages[err_idx - 1 : err_idx + 1]
                        st.session_state["pending_question"] = clean_q
                        st.rerun()

# Execute best-effort clipboard writes outside message bubbles so no iframe container affects bubble height.
pending_clip = st.session_state.pop("_pending_clipboard_text", None)
if pending_clip:
    payload = json.dumps(str(pending_clip))
    components.html(
        f"<script>navigator.clipboard && navigator.clipboard.writeText({payload}).catch(()=>{{}});</script>",
        height=0,
    )
