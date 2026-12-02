from __future__ import annotations

import html
from typing import Any

import streamlit as st

from frontend.styles.theme import SOURCE_META, THEME_COLORS, lucide_svg, render_html_block, status_pill


def render_source_selector(sys_status: dict[str, Any], disabled: bool = False) -> list[str] | None:
    """Render 5 selectable enterprise source cards cleanly in ONE place (Investigate workspace)."""
    is_technical = st.session_state.get("ui_view_mode", "Business View") == "Technical View"
    sources_info = sys_status["sources"]

    mode = st.radio(
        "Source Selection Mode",
        ["Auto-select all available sources", "Manual source selection"],
        horizontal=True,
        disabled=disabled,
        key="inv_source_mode",
        label_visibility="collapsed",
    )
    auto_mode = mode == "Auto-select all available sources"

    checks: dict[str, bool] = dict(st.session_state.get("inv_source_checks", {}))
    cols = st.columns(5, gap="small")

    selected_manual: list[str] = []
    for idx, key in enumerate(("documents", "sql", "logs", "emails", "slack")):
        meta = SOURCE_META[key]
        info = sources_info[key]
        is_avail = bool(info["available"])
        is_selected = is_avail if auto_mode else (is_avail and bool(checks.get(key, True)))

        card_cls = "mwi-source-card"
        if not is_avail:
            card_cls += " disabled"
        elif is_selected:
            card_cls += " selected"

        icon_color = THEME_COLORS["accent"] if (is_avail and is_selected) else THEME_COLORS["muted"]
        with cols[idx]:
            render_html_block(
                f"""
                <div class="{card_cls}">
                    <div class="mwi-source-title">
                        <span style="display:flex;align-items:center;gap:0.35rem;">
                            {lucide_svg(meta["icon"], size=14, color=icon_color)}
                            <span>{html.escape(meta["label"])}</span>
                        </span>
                        {status_pill(info["status"], info["tone"])}
                    </div>
                    <div class="mwi-source-sub">{html.escape(meta["subtitle"])}</div>
                    <div class="mwi-source-metric">{html.escape(info["metric"])}</div>
                </div>
                """
            )
            if not auto_mode:
                toggled = st.checkbox(
                    f"Enable {meta['label']}",
                    value=is_selected,
                    disabled=disabled or (not is_avail),
                    key=f"src_chk_{key}",
                )
                checks[key] = toggled
                if is_avail and toggled:
                    selected_manual.append(key)

    if not auto_mode:
        st.session_state["inv_source_checks"] = checks

    if is_technical:
        st.caption(
            "Selecting an available source makes it eligible for planning; Source Execution Transparency records "
            "whether each source was actually queried and returned relevant evidence."
        )
    else:
        st.caption("After the run, you'll see which sources were actually searched and what each one returned.")

    if auto_mode:
        return None
    return selected_manual if selected_manual else []
