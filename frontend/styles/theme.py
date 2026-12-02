from __future__ import annotations

import html
import streamlit as st

# Single authoritative color & design token map across the UI
THEME_COLORS: dict[str, str] = {
    "bg": "#0B0F17",
    "sidebar_bg": "#0E131D",
    "surface": "#131823",
    "surface_2": "#182132",
    "border": "#263147",
    "border_strong": "#394866",
    "text": "#F1F5F9",
    "muted": "#AAB7CB",       # >= 6.3:1 contrast on #131823 (WCAG AA compliant)
    "mono": "#C7D4E6",        # >= 8.2:1 contrast for monospace counts/metadata
    "accent": "#6366F1",      # Primary Indigo accent
    "accent_hover": "#4F46E5",
    "teal": "#14B8A6",
    "green": "#10B981",
    "blue": "#60A5FA",
    "violet": "#A78BFA",
    "amber": "#F59E0B",
    "orange": "#FB923C",
    "pink": "#F472B6",
    "red": "#EF4444",         # Reserved strictly for failures & destructive actions
    # High-contrast WCAG AA pill/chip foregrounds against dark dim backgrounds
    "blue_fg": "#BFDBFE",
    "teal_fg": "#99F6E4",
    "violet_fg": "#DDD6FE",
    "amber_fg": "#FDE68A",
    "pink_fg": "#FBCFE8",
}

CLASSIFICATION_TONE_MAP: dict[str, str] = {
    "CONFIRMED_FACT": "green",
    "CONFIRMED": "green",
    "SUPPORTED_HYPOTHESIS": "blue",
    "SUPPORTED": "blue",
    "ANOMALY_DETECTED": "orange",
    "POLICY_ONLY": "indigo",
    "INCONCLUSIVE": "amber",
    "NON_COMPARABLE_SCOPE": "amber",
    "NOT_SUPPORTED": "red",
}

SOURCE_TONE_MAP: dict[str, str] = {
    "doc": "blue",
    "document": "blue",
    "sql": "teal",
    "log": "violet",
    "email": "amber",
    "slack": "pink",
}

SOURCE_UI_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("doc", "Docs", "file-text"),
    ("sql", "Database", "database"),
    ("email", "Emails", "mail"),
    ("slack", "Slack", "message-square"),
    ("log", "Logs", "terminal"),
)

_LUCIDE_PATHS: dict[str, str] = {
    "radar": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/><path d="M12 3v4M21 12h-4"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
    "workflow": '<rect x="3" y="3" width="6" height="6" rx="1"/><rect x="15" y="3" width="6" height="6" rx="1"/><rect x="9" y="15" width="6" height="6" rx="1"/><path d="M6 9v3a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V9M12 14v1"/>',
    "file-text": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h6"/>',
    "database": '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3"/>',
    "terminal": '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
    "message-square": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    "check-circle": '<circle cx="12" cy="12" r="9"/><path d="m9 12 2 2 4-4"/>',
    "alert-triangle": '<path d="m10.3 3.9-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3.1l-8-14a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
    "x-circle": '<circle cx="12" cy="12" r="9"/><path d="m15 9-6 6M9 9l6 6"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "activity": '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
    "git-branch": '<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><path d="M6 8.5v7M18 8.5a6 6 0 0 1-6 6H8.5"/>',
}

SOURCE_META: dict[str, dict[str, str]] = {
    "documents": {
        "label": "Documents",
        "subtitle": "PDFs, reports and policies",
        "icon": "file-text",
        "citation": "[DOC: file#pN]",
    },
    "sql": {
        "label": "SQL Database",
        "subtitle": "Structured business records",
        "icon": "database",
        "citation": "[SQL: table:pk]",
    },
    "logs": {
        "label": "System Logs",
        "subtitle": "Operational and audit records",
        "icon": "terminal",
        "citation": "[LOG: file:line]",
    },
    "emails": {
        "label": "Emails",
        "subtitle": "Corporate communications",
        "icon": "mail",
        "citation": "[EMAIL: email_id]",
    },
    "slack": {
        "label": "Slack",
        "subtitle": "Internal discussions",
        "icon": "message-square",
        "citation": "[SLACK: msg_id]",
    },
}


def lucide_svg(name: str, size: int = 16, color: str = "currentColor") -> str:
    """Return a clean inline Lucide-style SVG icon."""
    paths = _LUCIDE_PATHS.get(name, _LUCIDE_PATHS["activity"])
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{html.escape(color)}" '
        f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
        f'style="vertical-align:-2px;flex-shrink:0;">{paths}</svg>'
    )


def status_pill(label: str, tone: str = "neutral", tooltip: str = "") -> str:
    """Render a compact semantic status pill with optional accessible title tooltip."""
    title_attr = f' title="{html.escape(tooltip)}"' if tooltip else ""
    return f'<span class="mwi-pill mwi-pill-{html.escape(tone)}"{title_attr}>{html.escape(label)}</span>'


def classification_badge(classification: str) -> str:
    """Map epistemic finding classification consistently across summary badges, cards, and prose."""
    cls = str(classification or "INCONCLUSIVE").strip().upper()
    tone = CLASSIFICATION_TONE_MAP.get(cls, "neutral")
    return f'<span class="mwi-pill mwi-pill-{tone}">{html.escape(cls)}</span>'


def render_html_block(markup: str) -> None:
    """Render HTML cleanly without CommonMark treating 4-space indentation or blank lines as code blocks."""
    compact = "\n".join(line.strip() for line in markup.splitlines() if line.strip())
    st.markdown(compact, unsafe_allow_html=True)


def inject_enterprise_theme() -> None:
    """Inject Linear/Stripe/SOC-inspired dark CSS tokens across the Streamlit shell."""
    c = THEME_COLORS
    st.markdown(
        f"""
        <style>
        :root {{
            --mwi-bg: {c["bg"]};
            --mwi-sidebar-bg: {c["sidebar_bg"]};
            --mwi-surface: {c["surface"]};
            --mwi-surface-2: {c["surface_2"]};
            --mwi-border: {c["border"]};
            --mwi-border-strong: {c["border_strong"]};
            --mwi-text: {c["text"]};
            --mwi-muted: {c["muted"]};
            --mwi-mono: {c["mono"]};
            --mwi-accent: {c["accent"]};
            --mwi-accent-hover: {c["accent_hover"]};
            --mwi-accent-dim: rgba(99, 102, 241, 0.16);
            --mwi-teal: {c["teal"]};
            --mwi-teal-dim: rgba(20, 184, 166, 0.16);
            --mwi-green: {c["green"]};
            --mwi-green-dim: rgba(16, 185, 129, 0.16);
            --mwi-amber: {c["amber"]};
            --mwi-amber-dim: rgba(245, 158, 11, 0.16);
            --mwi-orange: {c["orange"]};
            --mwi-orange-dim: rgba(251, 146, 60, 0.16);
            --mwi-red: {c["red"]};
            --mwi-red-dim: rgba(239, 68, 68, 0.16);
            --mwi-blue: {c["blue"]};
            --mwi-blue-dim: rgba(96, 165, 250, 0.16);
            --mwi-violet: {c["violet"]};
            --mwi-violet-dim: rgba(167, 139, 250, 0.16);
            --mwi-pink: {c["pink"]};
            --mwi-pink-dim: rgba(244, 114, 182, 0.16);
            --mwi-blue-fg: {c["blue_fg"]};
            --mwi-teal-fg: {c["teal_fg"]};
            --mwi-violet-fg: {c["violet_fg"]};
            --mwi-amber-fg: {c["amber_fg"]};
            --mwi-pink-fg: {c["pink_fg"]};
        }}

        /* Centered 860px chat column matching bottom chat input width; page itself scrolls */
        .block-container {{
            max-width: 860px;
            padding-top: 1.25rem;
            padding-bottom: 8.5rem !important;
            margin: 0 auto;
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
        }}
        [data-testid="stBottomBlockContainer"],
        [data-testid="stBottom"] > div {{
            max-width: 860px;
            margin: 0 auto;
        }}

        section[data-testid="stSidebar"] {{
            background-color: var(--mwi-sidebar-bg);
            border-right: 1px solid var(--mwi-border);
        }}
        section[data-testid="stSidebar"] .block-container {{
            padding-top: 0.8rem;
            padding-bottom: 1rem;
        }}
        section[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {{
            gap: 0.48rem;
        }}

        /* Consistent WCAG AA contrast on Streamlit secondary helper text */
        [data-testid="stCaptionContainer"], .stCaption {{
            color: var(--mwi-muted) !important;
        }}

        /* Compact Header */
        .mwi-header {{
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 0.75rem;
            padding: 0.8rem 1.1rem;
            margin-bottom: 0.85rem;
            background: linear-gradient(135deg, var(--mwi-surface) 0%, var(--mwi-surface-2) 100%);
            border: 1px solid var(--mwi-border);
            border-radius: 12px;
        }}
        .mwi-brand {{
            display: flex;
            align-items: center;
            gap: 0.7rem;
        }}
        .mwi-brand-mark {{
            width: 34px;
            height: 34px;
            border-radius: 9px;
            background: var(--mwi-accent-dim);
            border: 1px solid rgba(99, 102, 241, 0.45);
            display: flex;
            align-items: center;
            justify-content: center;
            color: var(--mwi-accent);
        }}
        .mwi-brand-title {{
            font-size: 1.05rem;
            font-weight: 650;
            color: var(--mwi-text);
            letter-spacing: -0.015em;
            line-height: 1.2;
        }}
        .mwi-brand-sub {{
            font-size: 0.78rem;
            color: var(--mwi-muted);
            margin-top: 1px;
        }}
        .mwi-header-meta {{
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.45rem;
        }}

        /* Navigation tabs — non-clipped & responsive */
        .stTabs [data-baseweb="tab-list"] {{
            gap: 0.35rem;
            flex-wrap: wrap;
            border-bottom: 1px solid var(--mwi-border);
            padding-bottom: 0.25rem;
            margin-bottom: 0.75rem;
        }}
        .stTabs [data-baseweb="tab"] {{
            height: auto;
            padding: 0.45rem 0.9rem;
            border-radius: 8px;
            background: transparent;
            color: var(--mwi-muted);
            font-size: 0.86rem;
            font-weight: 500;
            border: 1px solid transparent;
            white-space: nowrap;
        }}
        .stTabs [aria-selected="true"] {{
            background: var(--mwi-surface-2) !important;
            color: var(--mwi-text) !important;
            border: 1px solid var(--mwi-border-strong) !important;
        }}

        /* Primary CTA styling (Calm Indigo) */
        div.stButton > button[kind="primary"] {{
            background: linear-gradient(180deg, var(--mwi-accent) 0%, var(--mwi-accent-hover) 100%);
            border: 1px solid rgba(255, 255, 255, 0.14);
            color: #FFFFFF;
            font-weight: 600;
            border-radius: 8px;
            transition: filter 0.15s ease;
        }}
        div.stButton > button[kind="primary"]:hover:not(:disabled) {{
            filter: brightness(1.1);
        }}
        div.stButton > button[kind="secondary"] {{
            background: var(--mwi-surface);
            border: 1px solid var(--mwi-border);
            color: var(--mwi-text);
            border-radius: 8px;
            font-size: 0.82rem;
        }}
        div.stButton > button[kind="secondary"]:hover:not(:disabled) {{
            border-color: var(--mwi-accent);
        }}

        /* Destructive action styling (e.g. Clear Current Investigation) */
        .element-container:has(.mwi-danger-marker) + .element-container div.stButton > button {{
            background: var(--mwi-red-dim) !important;
            border: 1px solid rgba(239, 68, 68, 0.5) !important;
            color: #FCA5A5 !important;
        }}
        .element-container:has(.mwi-danger-marker) + .element-container div.stButton > button:hover:not(:disabled) {{
            background: rgba(239, 68, 68, 0.28) !important;
            border-color: var(--mwi-red) !important;
        }}

        /* Sticky CTA bar at bottom of viewport on Investigate tab */
        .element-container:has(.mwi-sticky-cta-marker) + .element-container {{
            position: sticky;
            bottom: 0.75rem;
            z-index: 50;
            background: rgba(11, 15, 23, 0.92);
            backdrop-filter: blur(8px);
            padding: 0.45rem 0;
            border-radius: 10px;
        }}

        /* Type scale */
        .mwi-hero-title {{
            font-size: 1.38rem;
            font-weight: 650;
            letter-spacing: -0.02em;
            color: var(--mwi-text);
            margin: 0.15rem 0 0.22rem 0;
        }}
        .mwi-hero-sub {{
            font-size: 0.88rem;
            color: var(--mwi-muted);
            margin-bottom: 0.75rem;
        }}
        .mwi-results-title {{
            font-size: 1.24rem;
            font-weight: 650;
            letter-spacing: -0.015em;
            line-height: 1.32;
            color: var(--mwi-text);
            margin-bottom: 0.25rem;
        }}
        .mwi-results-meta {{
            font-size: 0.78rem;
            color: var(--mwi-mono);
            margin-bottom: 0.7rem;
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.5rem;
        }}
        .mwi-section-title {{
            font-size: 0.96rem;
            font-weight: 600;
            color: var(--mwi-text);
            margin: 0.65rem 0 0.35rem 0;
        }}

        /* Selectable source cards */
        .mwi-source-card {{
            background: var(--mwi-surface);
            border: 1px solid var(--mwi-border);
            border-radius: 10px;
            padding: 0.72rem 0.8rem;
            min-height: 92px;
            margin-bottom: 0.35rem;
            transition: border-color 0.15s ease, background 0.15s ease;
        }}
        .mwi-source-card.selected {{
            background: linear-gradient(180deg, rgba(99, 102, 241, 0.10) 0%, #141C2E 100%);
            border-color: rgba(99, 102, 241, 0.65);
        }}
        .mwi-source-card.disabled {{
            opacity: 0.52;
            background: #0F141E;
        }}
        .mwi-source-title {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.35rem;
            font-size: 0.84rem;
            font-weight: 600;
            color: var(--mwi-text);
            margin-bottom: 0.22rem;
        }}
        .mwi-source-sub {{
            font-size: 0.76rem;
            color: var(--mwi-muted);
            line-height: 1.32;
        }}
        .mwi-source-metric {{
            font-size: 0.74rem;
            color: var(--mwi-mono);
            margin-top: 0.38rem;
            font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        }}

        /* Consistent Semantic Pills (Findings & Sources) */
        .mwi-pill {{
            display: inline-flex;
            align-items: center;
            gap: 0.28rem;
            padding: 0.16rem 0.54rem;
            border-radius: 999px;
            font-size: 0.72rem;
            font-weight: 600;
            letter-spacing: 0.02em;
            border: 1px solid var(--mwi-border);
            background: var(--mwi-surface-2);
            color: var(--mwi-text);
            white-space: nowrap;
        }}
        .mwi-pill-green {{ background: var(--mwi-green-dim); color: #6EE7B7; border-color: rgba(16, 185, 129, 0.42); }}
        .mwi-pill-blue {{ background: var(--mwi-blue-dim); color: #93C5FD; border-color: rgba(96, 165, 250, 0.42); }}
        .mwi-pill-teal {{ background: var(--mwi-teal-dim); color: #5EEAD4; border-color: rgba(20, 184, 166, 0.42); }}
        .mwi-pill-violet {{ background: var(--mwi-violet-dim); color: #C4B5FD; border-color: rgba(167, 139, 250, 0.42); }}
        .mwi-pill-indigo {{ background: var(--mwi-accent-dim); color: #A5B4FC; border-color: rgba(99, 102, 241, 0.45); }}
        .mwi-pill-orange {{ background: var(--mwi-orange-dim); color: #FDBA74; border-color: rgba(251, 146, 60, 0.45); }}
        .mwi-pill-amber {{ background: var(--mwi-amber-dim); color: #FCD34D; border-color: rgba(245, 158, 11, 0.42); }}
        .mwi-pill-pink {{ background: var(--mwi-pink-dim); color: #F9A8D4; border-color: rgba(244, 114, 182, 0.42); }}
        .mwi-pill-red {{ background: var(--mwi-red-dim); color: #FCA5A5; border-color: rgba(239, 68, 68, 0.45); }}
        .mwi-pill-slate {{ background: rgba(148, 163, 184, 0.16); color: #E2E8F0; border-color: rgba(148, 163, 184, 0.38); }}
        .mwi-pill-neutral {{ background: var(--mwi-surface-2); color: var(--mwi-muted); }}

        /* Cards & Headline Conclusions */
        .mwi-card {{
            background: var(--mwi-surface);
            border: 1px solid var(--mwi-border);
            border-radius: 10px;
            padding: 0.9rem 1.05rem;
            margin-bottom: 0.65rem;
        }}
        .mwi-headline-card {{
            background: linear-gradient(135deg, var(--mwi-surface) 0%, #151E30 100%);
            border: 1px solid var(--mwi-border-strong);
            border-left: 3px solid var(--mwi-accent);
            border-radius: 10px;
            padding: 0.85rem 1.05rem;
            margin-bottom: 0.7rem;
        }}
        .mwi-finding-card {{
            background: var(--mwi-surface);
            border: 1px solid var(--mwi-border);
            border-left: 3px solid var(--mwi-border-strong);
            border-radius: 10px;
            padding: 0.85rem 1rem;
            margin-bottom: 0.65rem;
        }}
        .mwi-finding-top {{
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 0.4rem;
            margin-bottom: 0.4rem;
        }}
        .mwi-finding-claim {{
            font-size: 0.9rem;
            line-height: 1.5;
            color: var(--mwi-text);
            margin-bottom: 0.45rem;
        }}
        .mwi-finding-meta {{
            font-size: 0.78rem;
            color: var(--mwi-muted);
            line-height: 1.48;
        }}

        /* Color-coded clickable citation button containers (WCAG AA + keyboard focusable) */
        div.stButton > button:focus-visible {{
            outline: 2px solid var(--mwi-accent) !important;
            outline-offset: 2px !important;
        }}
        .element-container:has(.mwi-chip-blue) + .element-container div.stButton > button,
        [data-testid="stElementContainer"]:has(.mwi-chip-blue) + [data-testid="stElementContainer"] div.stButton > button {{
            border-color: rgba(96, 165, 250, 0.55) !important; background: var(--mwi-blue-dim) !important; color: var(--mwi-blue-fg) !important; font-size: 0.76rem !important; font-weight: 600 !important;
        }}
        .element-container:has(.mwi-chip-teal) + .element-container div.stButton > button,
        [data-testid="stElementContainer"]:has(.mwi-chip-teal) + [data-testid="stElementContainer"] div.stButton > button {{
            border-color: rgba(20, 184, 166, 0.55) !important; background: var(--mwi-teal-dim) !important; color: var(--mwi-teal-fg) !important; font-size: 0.76rem !important; font-weight: 600 !important;
        }}
        .element-container:has(.mwi-chip-violet) + .element-container div.stButton > button,
        [data-testid="stElementContainer"]:has(.mwi-chip-violet) + [data-testid="stElementContainer"] div.stButton > button {{
            border-color: rgba(167, 139, 250, 0.55) !important; background: var(--mwi-violet-dim) !important; color: var(--mwi-violet-fg) !important; font-size: 0.76rem !important; font-weight: 600 !important;
        }}
        .element-container:has(.mwi-chip-amber) + .element-container div.stButton > button,
        [data-testid="stElementContainer"]:has(.mwi-chip-amber) + [data-testid="stElementContainer"] div.stButton > button {{
            border-color: rgba(245, 158, 11, 0.55) !important; background: var(--mwi-amber-dim) !important; color: var(--mwi-amber-fg) !important; font-size: 0.76rem !important; font-weight: 600 !important;
        }}
        .element-container:has(.mwi-chip-pink) + .element-container div.stButton > button,
        [data-testid="stElementContainer"]:has(.mwi-chip-pink) + [data-testid="stElementContainer"] div.stButton > button {{
            border-color: rgba(244, 114, 182, 0.55) !important; background: var(--mwi-pink-dim) !important; color: var(--mwi-pink-fg) !important; font-size: 0.76rem !important; font-weight: 600 !important;
        }}
        .element-container:has(.mwi-chip-unverified) + .element-container div.stButton > button,
        [data-testid="stElementContainer"]:has(.mwi-chip-unverified) + [data-testid="stElementContainer"] div.stButton > button {{
            border: 1.5px dashed var(--mwi-amber) !important;
            background: var(--mwi-amber-dim) !important;
            color: var(--mwi-amber-fg) !important;
            font-size: 0.76rem !important;
            font-weight: 600 !important;
        }}
        /* Collapse marker containers inside flex chip rows so chips sit compactly with uniform spacing */
        [data-testid="stElementContainer"]:has(.mwi-chip-blue):not(:has(button)),
        [data-testid="stElementContainer"]:has(.mwi-chip-teal):not(:has(button)),
        [data-testid="stElementContainer"]:has(.mwi-chip-violet):not(:has(button)),
        [data-testid="stElementContainer"]:has(.mwi-chip-amber):not(:has(button)),
        [data-testid="stElementContainer"]:has(.mwi-chip-pink):not(:has(button)),
        [data-testid="stElementContainer"]:has(.mwi-chip-unverified):not(:has(button)),
        [data-testid="stElementContainer"]:has(.mwi-user-marker):not(:has(button)) {{
            position: absolute !important;
            width: 0 !important;
            height: 0 !important;
            margin: 0 !important;
            padding: 0 !important;
            overflow: hidden !important;
            pointer-events: none !important;
        }}
        [data-testid="stChatMessage"] div.stButton > button {{
            width: auto !important;
            max-width: 100% !important;
            height: auto !important;
            white-space: normal !important;
            text-align: left !important;
            padding: 0.24rem 0.62rem !important;
            min-height: 1.85rem !important;
            line-height: 1.3 !important;
        }}
        [data-testid="stDialog"] [data-testid="stCode"] pre {{
            max-height: 280px;
            overflow-y: auto;
        }}

        /* Execution stages & Sidebar recent rows */
        .mwi-stage-row {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            padding: 0.42rem 0.7rem;
            border-radius: 8px;
            background: var(--mwi-surface);
            border: 1px solid var(--mwi-border);
            margin-bottom: 0.35rem;
            font-size: 0.82rem;
        }}
        .mwi-recent-row {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.35rem;
            font-size: 0.74rem;
            color: var(--mwi-mono);
            margin: 0.15rem 0 0.1rem 0;
        }}
        .mwi-dot {{
            display: inline-block;
            width: 8px;
            height: 8px;
            border-radius: 999px;
            margin-right: 4px;
            flex-shrink: 0;
        }}
        .mwi-dot-green {{ background: var(--mwi-green); }}
        .mwi-dot-amber {{ background: var(--mwi-amber); }}
        .mwi-dot-red {{ background: var(--mwi-red); }}

        /* Single-page chat interface layout, non-clipped cards, real list spacing, and user/assistant alignment */
        [data-testid="stChatMessage"] {{
            background: var(--mwi-surface);
            border: 1px solid var(--mwi-border);
            border-radius: 12px;
            padding: 0.95rem 1.15rem 1.35rem 1.15rem !important;
            margin: 0 auto 0.85rem auto;
            width: 100%;
            max-width: 860px;
            height: auto !important;
            min-height: 0 !important;
            max-height: none !important;
            overflow: visible !important;
        }}
        [data-testid="stChatMessage"] > div,
        [data-testid="stChatMessageContent"],
        [data-testid="stChatMessage"] [data-testid="stVerticalBlock"],
        [data-testid="stChatMessage"] [data-testid="stHorizontalBlock"],
        [data-testid="stChatMessage"] [data-testid="stElementContainer"],
        [data-testid="stChatMessage"] [data-testid="stExpander"],
        [data-testid="stChatMessage"] [data-testid="stExpanderDetails"] {{
            height: auto !important;
            min-height: 0 !important;
            max-height: none !important;
            overflow: visible !important;
        }}
        [data-testid="stChatMessage"]:has(.mwi-user-marker) {{
            background: transparent !important;
            border: none !important;
            padding: 0.2rem 0 !important;
            flex-direction: row-reverse !important;
            width: 100%;
            max-width: 860px;
            margin: 0 auto 0.75rem auto;
        }}
        [data-testid="stChatMessage"]:has(.mwi-user-marker) [data-testid="stChatMessageContent"] {{
            background: var(--mwi-accent-dim) !important;
            border: 1px solid var(--mwi-border-strong) !important;
            border-radius: 12px !important;
            padding: 0.72rem 1rem !important;
            width: fit-content !important;
            max-width: 82% !important;
            margin-left: auto !important;
            margin-right: 0 !important;
        }}
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] p {{
            line-height: 1.55;
            margin-bottom: 0.45rem;
        }}
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] ul {{
            padding-left: 1.25rem;
            margin: 0.2rem 0 0 0;
        }}
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] ul li {{
            line-height: 1.55;
            margin-bottom: 0.42rem;
            padding-left: 0.15rem;
        }}
        [data-testid="stChatMessage"] code {{
            color: var(--mwi-text);
            background: var(--mwi-surface-2);
            border: 1px solid var(--mwi-border);
            padding: 0.08rem 0.32rem;
            border-radius: 5px;
            font-size: 0.84em;
        }}
        .mwi-chip-group-label {{
            font-size: 0.72rem;
            font-weight: 650;
            color: var(--mwi-muted);
            text-transform: uppercase;
            letter-spacing: 0.04em;
            margin: 0.45rem 0 0.22rem 0;
        }}
        .mwi-section-label {{
            font-size: 0.72rem;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: var(--mwi-muted);
            margin: 0 0 6px 0;
        }}
        .mwi-section-divider {{
            border: none;
            border-top: 1px solid var(--mwi-border);
            margin: 16px 0 12px 0;
        }}
        .mwi-cite-row {{
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.4rem;
            margin-top: 0.55rem;
            margin-bottom: 0.35rem;
            overflow: visible;
        }}
        .mwi-amber-note {{
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            font-size: 0.78rem;
            color: var(--mwi-amber);
            background: var(--mwi-amber-dim);
            border: 1px solid rgba(245, 158, 11, 0.35);
            border-radius: 8px;
            padding: 0.28rem 0.65rem;
            margin-top: 0.35rem;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )
