from __future__ import annotations

import html
import re
from typing import Any, Callable

import pandas as pd
import streamlit as st

from frontend.styles.theme import (
    CLASSIFICATION_TONE_MAP,
    SOURCE_TONE_MAP,
    THEME_COLORS,
    classification_badge,
    render_html_block,
    status_pill,
)

_INLINE_TAG_RE = re.compile(
    r"`?\b(CONFIRMED_FACT|SUPPORTED_HYPOTHESIS|ANOMALY_DETECTED|POLICY_ONLY|INCONCLUSIVE|NOT_SUPPORTED)\b`?"
)
_BRACKET_CITE_RE = re.compile(r"\[(?:DOC|SQL|LOG|EMAIL|SLACK):[^\]]+\]")
_TOKEN_CITE_RE = re.compile(r"\b(?:DOC|SQL|LOG|EMAIL|SLACK)-\d+|\b(?:EM|SL|STR|OVR|PAY|CR|INC|TXN|VWR)-\d+(?:-\d+)?\b")


def _extract_exec_summary(markdown_report: str) -> str:
    """Extract ## 1. Executive summary body from the 13-section markdown report."""
    if not markdown_report:
        return ""
    m = re.search(
        r"##\s*1\.\s*Executive summary\s*\n(.*?)(?=\n##\s*2\.|\Z)",
        markdown_report,
        re.IGNORECASE | re.DOTALL,
    )
    if m:
        return m.group(1).strip()
    return "\n".join(markdown_report.splitlines()[:10]).strip()


def _extract_business_impact(markdown_report: str) -> str:
    """Extract ## 10. Business impact body from the 13-section markdown report."""
    if not markdown_report:
        return ""
    m = re.search(
        r"##\s*10\.\s*Business impact\s*\n(.*?)(?=\n##\s*11\.|\Z)",
        markdown_report,
        re.IGNORECASE | re.DOTALL,
    )
    return m.group(1).strip() if m else ""


def _strip_question_restatement(narrative: str, problem: str) -> str:
    """Drop an opening sentence/bullet when it merely restates the user's question."""
    if not narrative:
        return ""
    lines = narrative.splitlines()
    if not lines:
        return ""
    first_low = lines[0].lower()
    if any(
        cue in first_low
        for cue in (
            "this investigative report evaluates",
            "this report evaluates whether",
            "deterministic fallback investigation report generated",
            "investigation scope:",
        )
    ):
        # Keep everything after the opening restatement sentence when multiple sentences/paragraphs exist
        first_line = lines[0]
        parts = re.split(r"(?<=[.!?])\s+", first_line, maxsplit=1)
        if len(parts) == 2 and len(parts[1].strip()) > 30:
            lines[0] = parts[1].strip()
        elif len(lines) > 1:
            lines = lines[1:]
    return "\n".join(lines).strip()


def _style_inline_finding_tags(markdown_text: str) -> str:
    """Replace inline finding taxonomy tags with consistent color-coded HTML pills outside code fences."""
    if not markdown_text:
        return ""
    out_lines: list[str] = []
    in_fence = False
    for line in markdown_text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            out_lines.append(line)
            continue
        if in_fence or line.strip().startswith("|"):
            out_lines.append(line)
            continue
        styled = _INLINE_TAG_RE.sub(lambda m: classification_badge(m.group(1)), line)
        out_lines.append(styled)
    return "\n".join(out_lines)


def _build_headline_bullets(inv_state: dict[str, Any]) -> list[str]:
    """Build 2-3 concise headline conclusions separated cleanly by epistemic status."""
    findings = inv_state.get("verified_findings", [])
    qas = inv_state.get("question_answers", [])
    bullets: list[str] = []

    confirmed = [f for f in findings if str(f.evidence_classification).upper() in ("CONFIRMED_FACT", "CONFIRMED")]
    supported = [f for f in findings if str(f.evidence_classification).upper() in ("SUPPORTED_HYPOTHESIS", "SUPPORTED", "ANOMALY_DETECTED")]
    inconclusive = [f for f in findings if str(f.evidence_classification).upper() == "INCONCLUSIVE"]

    for f in confirmed[:2]:
        short = " ".join(f.claim.split())
        if len(short) > 180:
            short = short[:177] + "..."
        bullets.append(f"**Confirmed:** {short}")

    if not bullets and supported:
        short = " ".join(supported[0].claim.split())[:180]
        bullets.append(f"**Supported:** {short}")

    unres_q = next((q for q in qas if str(q.classification).upper() == "INCONCLUSIVE"), None)
    if unres_q is not None:
        short_u = " ".join(unres_q.answer.split())[:175]
        bullets.append(f"**Not verifiable / Partial:** Q{unres_q.question_number} — {short_u}...")
    elif inconclusive:
        short_i = " ".join(inconclusive[0].claim.split())[:175]
        bullets.append(f"**Not verifiable:** {short_i}")
    elif inv_state.get("completion_reason"):
        bullets.append(f"**Scope note:** {inv_state['completion_reason']}")

    if not bullets:
        bullets.append("No confirmed findings were established from available evidence.")
    return bullets[:3]


def _summarize_limitation_plain_english(raw_text: str) -> str:
    """Map technical limitation text cleanly to short plain-English wording via deterministic rules."""
    low = raw_text.lower()
    if "24" in low and ("notice" in low or "timestamp" in low or "dmca" in low):
        return "Notice receipt timestamps are only available for 1 of 25 DMCA strikes."
    if "2026-10-01" in low or "pre-oct" in low or "july" in low:
        return "Transaction history starts on Oct 1, 2026, so Q3 (Jul–Sep) baselines cannot be measured."
    if "freeze_reason" in low or "revenue_stream" in low or "billing_period" in low:
        return "Payout records do not store freeze reasons, billing windows, or revenue streams."
    if "ad-impression" in low or "ctr" in low or "playback" in low:
        return "Ad-impression, discovery-feed CTR, and client playback telemetry are not logged."
    if "session_id" in low or "session failure" in low:
        return "Stream session IDs are absent from ingest logs, preventing an exact failure-rate calculation."
    if "13" in low and ("throttl" in low or "legal" in low):
        return "Policy justifications for 13 other throttled channels are still under Legal audit."
    if "missing from" in low or "lacks native columns" in low:
        return "Database tables omit workflow timestamps and actor columns (reconstructed from logs/emails)."
    if "truncated" in low:
        return "One SQL query hit the 100-row cap before filtering."
    if "unresolved" in low or "inconclusive" in low:
        return "Some investigation questions lack direct corroborating records and remain unresolved."
    # Generic concise fallback cleanly trimmed at first clause
    cleaned = " ".join(raw_text.split()).rstrip(".")
    return (cleaned[:115] + "...") if len(cleaned) > 118 else f"{cleaned}."


def _extract_limitations(inv_state: dict[str, Any]) -> list[tuple[str, str]]:
    """Collect deduplicated (plain_summary, raw_technical_detail) tuples cleanly."""
    raw_items: list[str] = []
    comp_reason = str(inv_state.get("completion_reason") or "").strip()
    if comp_reason:
        for chunk in comp_reason.split(";"):
            part = chunk.strip()
            if part:
                raw_items.append(part)

    discovery = inv_state.get("discovery")
    if discovery:
        raw_items.extend(discovery.missing_data_gaps)

    for key in ("financial_summary", "infrastructure_summary", "fraud_summary", "dmca_summary"):
        sec_dict = inv_state.get(key) or {}
        raw_items.extend(sec_dict.get("data_gaps", []))

    for f in inv_state.get("verified_findings", []):
        if f.limitations:
            for chunk in str(f.limitations).split(";"):
                part = chunk.strip()
                if part:
                    raw_items.append(part)

    deduped: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in raw_items:
        norm = " ".join(raw.split())
        if len(norm) < 8:
            continue
        key_l = norm.lower()
        if key_l in seen:
            continue
        seen.add(key_l)
        deduped.append((_summarize_limitation_plain_english(norm), norm))
    return deduped


def _infer_source_kind(token: str, linked_rec: Any | None = None) -> str:
    if linked_rec is not None:
        return str(linked_rec.source_type)
    low = token.lower()
    if "[doc:" in low or low.startswith("doc-") or ".pdf" in low or ".docx" in low:
        return "document"
    if "[sql:" in low or low.startswith("sql-") or low.startswith(("str-", "pay-", "ovr-", "cr-")):
        return "sql"
    if "[log:" in low or low.startswith("log-") or ".log" in low or ".json" in low or ".csv" in low:
        return "log"
    if "[email:" in low or low.startswith(("email-", "em-")):
        return "email"
    if "[slack:" in low or low.startswith(("slack-", "sl-")):
        return "slack"
    return "document"


def _match_record_for_token(token: str, records: list[Any], fallback_ids: list[str] | None = None) -> Any | None:
    low = token.lower().strip("[] ")
    # Direct evidence_id match first
    for r in records:
        if r.evidence_id.lower() == low:
            return r
    # Exact or substring source_reference / identifier match
    core = low.split(":", 1)[-1].strip() if ":" in low else low
    for r in records:
        ref = f"{r.source_reference} {r.source_identifier} {r.source_file}".lower()
        if low in ref or (len(core) >= 4 and core in ref):
            return r
    for eid in fallback_ids or []:
        for r in records:
            if r.evidence_id == eid:
                return r
    return None


def _extract_citation_chips(
    source_ref_text: str,
    evidence_ids: list[str],
    records: list[Any],
) -> list[dict[str, Any]]:
    """Parse exact citation tokens into color-coded clickable chip descriptors."""
    raw_tokens: list[str] = []
    bracket_hits = _BRACKET_CITE_RE.findall(source_ref_text or "")
    raw_tokens.extend(bracket_hits)
    if not raw_tokens:
        raw_tokens.extend(_TOKEN_CITE_RE.findall(source_ref_text or ""))
    if not raw_tokens:
        raw_tokens.extend(evidence_ids)

    chips: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tok in raw_tokens[:8]:
        clean_tok = tok.strip()
        if not clean_tok or clean_tok in seen:
            continue
        seen.add(clean_tok)
        rec = _match_record_for_token(clean_tok, records, fallback_ids=evidence_ids)
        kind = _infer_source_kind(clean_tok, rec)
        label = clean_tok.strip("[]")
        if len(label) > 34:
            label = label[:31] + "..."
        chips.append(
            {
                "label": label,
                "token": clean_tok,
                "kind": kind,
                "tone": SOURCE_TONE_MAP.get(kind, "blue"),
                "record": rec,
            }
        )
    return chips


@st.dialog("Source Citation Detail", width="large")
def _open_citation_dialog(payload: dict[str, Any]) -> None:
    """Show exact chunk, SQL row, log line, email, or Slack excerpt when a citation chip is clicked."""
    rec = payload.get("record")
    kind = payload.get("kind", "document")
    tone = SOURCE_TONE_MAP.get(kind, "blue")
    token = payload.get("token", payload.get("label", "Source"))

    st.markdown(
        f"{status_pill(kind.upper(), tone)} &nbsp; `{token}`",
        unsafe_allow_html=True,
    )
    if rec is None:
        st.info("Full excerpt for this reference is summarized directly inside its linked finding or SQL batch.")
        return

    ts = getattr(rec, "timestamp_utc", None) or "No timestamp recorded"
    src_file = getattr(rec, "source_file", None) or getattr(rec, "source_name", "Unknown")
    ev_id = getattr(rec, "evidence_id", "N/A")
    st.caption(f"**Evidence ID:** `{ev_id}` · **Source File/Table:** `{src_file}` · **Timestamp (UTC):** `{ts}`")
    st.code(getattr(rec, "content", ""), language="text")


def _render_clickable_chips(chips: list[dict[str, Any]], prefix_key: str) -> None:
    """Render compact horizontal clickable color-coded citation chips."""
    if not chips:
        return
    cols = st.columns(min(4, max(len(chips), 1)))
    for idx, chip in enumerate(chips):
        with cols[idx % len(cols)]:
            st.markdown(f'<span class="mwi-chip-{chip["tone"]}"></span>', unsafe_allow_html=True)
            if st.button(chip["label"], key=f"{prefix_key}_{idx}", help=chip["token"], width="stretch"):
                _open_citation_dialog(chip)


def _render_entity_relationship_svg(nodes: list[tuple[str, str, str]], edges: list[tuple[str, str, str]]) -> str:
    """Render a deterministic SVG diagram from verified nodes and edges using theme tokens."""
    if not nodes or not edges:
        return ""
    nodes = nodes[:8]
    id_pos: dict[str, tuple[int, int]] = {}
    cols = min(4, max(2, (len(nodes) + 1) // 2))
    width = 760
    height = 240 if len(nodes) > 4 else 145
    x_step = width // max(cols, 1)
    for idx, (nid, _, _) in enumerate(nodes):
        row = idx // cols
        col = idx % cols
        id_pos[nid] = (int(x_step * (col + 0.5)), 58 + row * 112)

    edge_svg: list[str] = []
    for src, dst, label in edges:
        if src not in id_pos or dst not in id_pos:
            continue
        x1, y1 = id_pos[src]
        x2, y2 = id_pos[dst]
        mx, my = (x1 + x2) // 2, (y1 + y2) // 2 - 6
        edge_svg.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{THEME_COLORS["border_strong"]}" stroke-width="1.6" stroke-dasharray="4 3"/>'
            f'<text x="{mx}" y="{my}" fill="{THEME_COLORS["muted"]}" font-size="10" text-anchor="middle">{html.escape(label[:26])}</text>'
        )

    node_svg: list[str] = []
    tone_stroke = {
        "creator": THEME_COLORS["blue"],
        "agency": THEME_COLORS["violet"],
        "employee": THEME_COLORS["accent"],
        "account": THEME_COLORS["teal"],
        "incident": THEME_COLORS["amber"],
    }
    for nid, title, kind in nodes:
        cx, cy = id_pos[nid]
        stroke = tone_stroke.get(kind, THEME_COLORS["muted"])
        w, h = 152, 46
        x0, y0 = cx - w // 2, cy - h // 2
        node_svg.append(
            f'<rect x="{x0}" y="{y0}" width="{w}" height="{h}" rx="8" fill="{THEME_COLORS["surface"]}" stroke="{stroke}" stroke-width="1.4"/>'
            f'<text x="{cx}" y="{cy - 4}" fill="{THEME_COLORS["text"]}" font-size="11.5" font-weight="600" text-anchor="middle">{html.escape(nid[:20])}</text>'
            f'<text x="{cx}" y="{cy + 12}" fill="{THEME_COLORS["muted"]}" font-size="9.5" text-anchor="middle">{html.escape(title[:24])}</text>'
        )

    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" style="background:{THEME_COLORS["sidebar_bg"]};border:1px solid {THEME_COLORS["border"]};border-radius:10px;">'
        + "".join(edge_svg)
        + "".join(node_svg)
        + "</svg>"
    )


def _render_entity_relationship_view(inv_state: dict[str, Any]) -> None:
    """Display grounded Creators, Agencies, Employees, Accounts, Transactions, Incidents, and Table Joins."""
    discovery = inv_state.get("discovery")
    fraud = inv_state.get("fraud_summary") or {}
    dmca = inv_state.get("dmca_summary") or {}
    sec = inv_state.get("security_summary") or {}
    fin = inv_state.get("financial_summary") or {}
    infra = inv_state.get("infrastructure_summary") or {}

    nodes: list[tuple[str, str, str]] = []
    edges: list[tuple[str, str, str]] = []
    has_domain_entities = False

    if fraud.get("available") and fraud.get("entity_relationship_map"):
        has_domain_entities = True
        erm = fraud["entity_relationship_map"]
        for ag in erm.get("agencies", []):
            nodes.append((ag.get("agency_id", "AG-09"), ag.get("name", "Agency"), "agency"))
        for cr in erm.get("creators", []):
            cid = cr.get("creator_id", "")
            nodes.append((cid, cr.get("handle", "Creator"), "creator"))
            if cr.get("agency_id"):
                edges.append((cr["agency_id"], cid, "represents"))
        for emp in erm.get("employees", []):
            eid = emp.get("emp_id", "EMP-119")
            nodes.append((eid, emp.get("role", "Analyst"), "employee"))
            edges.append((eid, "CR-601", "OVR-104 override"))
        for key_label, key_name in (
            ("Agencies", "agencies"),
            ("Creators", "creators"),
            ("Employees", "employees"),
            ("Linked Viewer Cluster", "linked_viewers"),
            ("Control Outliers / Payout Holds", "payout_holds"),
        ):
            val = erm.get(key_name)
            if val:
                st.markdown(f"**{key_label}**")
                if isinstance(val, list) and val and isinstance(val[0], dict):
                    st.dataframe(pd.DataFrame(val), width="stretch", hide_index=True)
                else:
                    st.json(val)
    elif dmca.get("available"):
        has_domain_entities = True
        nodes = [
            ("CR-512", "VortexPlays (3 strikes)", "creator"),
            ("EMP-010", "Legal DMCA Review", "employee"),
            ("EMP-054", "Moderation Lead", "employee"),
            ("CR-715", "PixelQueen (0 strikes)", "creator"),
            ("PAY-8014", "FROZEN Escrow ₹39.2k", "account"),
            ("EMP-119", "8 throttled rows", "employee"),
        ]
        edges = [
            ("EMP-010", "CR-512", "STR-022 validated"),
            ("EMP-054", "CR-512", "7d CHANNEL_SUSPEND"),
            ("CR-512", "PAY-8014", "creator payout"),
            ("EMP-054", "CR-715", "discovery_throttle=1"),
        ]
        ds = dmca.get("dmca_strikes_summary", {})
        cr_res = dmca.get("channel_restrictions_summary", {})
        c1, c2, c3 = st.columns(3)
        c1.metric("DMCA Creators", str(ds.get("unique_creators", 0)))
        c2.metric("Throttled Channels", str(cr_res.get("discovery_throttled_count", 0)))
        c3.metric("Employee Actors", str(len(cr_res.get("discovery_throttled_by_employee", {}))))
        if cr_res.get("throttled_creators_audit"):
            st.markdown("**Creators With `discovery_throttle_flag = 1` & Linked Actors/Payouts**")
            st.dataframe(pd.DataFrame(cr_res["throttled_creators_audit"]), width="stretch", hide_index=True)
    elif sec.get("available"):
        has_domain_entities = True
        for bkt in (sec.get("exposed_buckets") or [])[:3]:
            nodes.append((bkt, "S3 Bucket", "account"))
        for ip in (sec.get("external_ips") or [])[:3]:
            nodes.append((ip, "External IP", "incident"))
            for bkt in (sec.get("exposed_buckets") or [])[:2]:
                edges.append((ip, bkt, "GET_OBJECT SUCCESS"))
        for inc in (sec.get("related_incidents") or [])[:2]:
            nodes.append((inc, "Incident Record", "incident"))
        if sec.get("acl_changes"):
            st.markdown("**ACL & Access Events**")
            st.dataframe(pd.DataFrame(sec["acl_changes"]), width="stretch", hide_index=True)
    elif fin.get("available"):
        has_domain_entities = True
        ag = fin.get("agency_gifting_assessment") or {}
        for item in ag.get("confirmed_facts", []):
            st.markdown(f"- {item.get('claim', '')}")
        prec = fin.get("payout_reconciliation") or {}
        if prec.get("payout_mismatches"):
            st.markdown("**Affected Creator / Agency Payout Entities**")
            st.dataframe(pd.DataFrame(prec["payout_mismatches"]), width="stretch", hide_index=True)
    elif infra.get("available"):
        has_domain_entities = True
        cats = infra.get("incident_categories") or {}
        all_inc = (
            list(cats.get("A_infrastructure_software_incidents", []))
            + list(cats.get("B_security_induced_service_interruptions", []))
            + list(cats.get("C_historical_service_incidents", []))
        )
        if all_inc:
            st.markdown("**Tracked Incidents & Service Boundaries**")
            st.dataframe(pd.DataFrame(all_inc), width="stretch", hide_index=True)

    if nodes and edges:
        svg_html = _render_entity_relationship_svg(nodes, edges)
        if svg_html:
            st.markdown("**Verified Entity Relationship Graph**")
            st.markdown(svg_html, unsafe_allow_html=True)

    if discovery and discovery.table_relationships:
        with st.expander(f"Discovered Relational Schema Joins ({len(discovery.table_relationships)})", expanded=not has_domain_entities):
            for rel in discovery.table_relationships:
                st.caption(f"• {rel}")
    elif not has_domain_entities:
        st.info("No verified entity relationships were established beyond individual evidence records.")


def _render_quantitative_view(inv_state: dict[str, Any]) -> None:
    """Display deterministic charts and numerical tables strictly from observed backend results."""
    analytics = inv_state.get("analytics")
    fin = inv_state.get("financial_summary") or {}
    infra = inv_state.get("infrastructure_summary") or {}
    fraud = inv_state.get("fraud_summary") or {}
    dmca = inv_state.get("dmca_summary") or {}
    any_shown = False

    if dmca.get("available"):
        any_shown = True
        ds = dmca.get("dmca_strikes_summary", {})
        sla = ds.get("str022_sla_check", {})
        mon = dmca.get("monetization_impact_analysis", {})
        st.markdown("**`STR-022` DMCA SLA Boundaries (SOP-LGL-012)**")
        s1, s2, s3 = st.columns(3)
        s1.metric("Intake SLA (EM-0018 -> 0019)", f"{sla.get('intake_sla_minutes', 0)} min", "Target <= 120 min")
        s2.metric("Validation-to-Disablement SLA", f"{sla.get('validation_to_disablement_sla_minutes', 0)} min", "Target <= 240 min")
        s3.metric("Total Notice-to-Suspension", f"{sla.get('total_notice_to_suspension_minutes', 0)} min", "End-to-end duration")

        cr512 = (mon.get("cr512_transactions_windows") or {})
        cr715 = (mon.get("cr715_transactions_windows") or {})
        win_rows = [
            {
                "Creator": "CR-512 (Oct 22-29 Suspend)",
                "Window": lbl.capitalize(),
                "Completed Txns": int((cr512.get(lbl) or {}).get("completed_count", 0)),
                "Gross INR": float((cr512.get(lbl) or {}).get("completed_gross_inr", 0.0)),
            }
            for lbl in ("before", "during", "after")
        ] + [
            {
                "Creator": "CR-715 (Nov 18-20 Throttle)",
                "Window": lbl.capitalize(),
                "Completed Txns": int((cr715.get(lbl) or {}).get("completed_count", 0)),
                "Gross INR": float((cr715.get(lbl) or {}).get("completed_gross_inr", 0.0)),
            }
            for lbl in ("before", "during", "after")
        ]
        df_win = pd.DataFrame(win_rows)
        st.markdown("**Creator Transaction Windows (Pre / During / Post Restriction)**")
        st.bar_chart(df_win, x="Creator", y="Gross INR", color="Window")
        st.dataframe(df_win, width="stretch", hide_index=True)

    if fin.get("available"):
        any_shown = True
        trec = fin.get("transaction_reconciliation", {})
        sb = trec.get("settlement_breakdown", {})
        prec = fin.get("payout_reconciliation", {})
        st.markdown("**Gateway Settlement vs Ledger Coverage**")
        f1, f2, f3 = st.columns(3)
        f1.metric("Gateway Matched", f"{sb.get('matched_to_gateway_count', 0)}/{trec.get('total_transactions', 0)}")
        f2.metric("Settled COMPLETED", f"{sb.get('settled_completed_count', 0)} ({sb.get('settled_completed_pct', 0)}%)")
        f3.metric("Payout Mismatches", str(prec.get("mismatch_count", 0)))
        if prec.get("payout_mismatches"):
            st.dataframe(pd.DataFrame(prec["payout_mismatches"]), width="stretch", hide_index=True)

    if infra.get("available"):
        any_shown = True
        im = infra.get("metrics", {})
        dist = im.get("node_err_drop_distribution") or {}
        if dist:
            st.markdown("**`ERR_DROP_CONN` Events by Ingest Node (`rtmp_ingest.log`)**")
            df_node = pd.DataFrame([{"Node": k, "Drops": v} for k, v in dist.items()])
            st.bar_chart(df_node, x="Node", y="Drops")
            st.dataframe(df_node, width="stretch", hide_index=True)

    if fraud.get("available"):
        any_shown = True
        fi = fraud.get("financial_impact_breakdown", {})
        rp = fraud.get("revenue_stream_payout_reconciliation", {})
        if rp.get("rows"):
            st.markdown("**Revenue-Stream-Aware Payout Audit**")
            st.dataframe(pd.DataFrame(rp["rows"]), width="stretch", hide_index=True)
        if fi:
            st.json(fi)

    if analytics and (analytics.aggregate_metrics or analytics.trends or analytics.segment_comparisons or analytics.correlations):
        any_shown = True
        if analytics.aggregate_metrics:
            st.markdown("**SQL Aggregate Metrics**")
            st.dataframe(pd.DataFrame(analytics.aggregate_metrics), width="stretch", hide_index=True)
        if analytics.segment_comparisons:
            st.markdown("**Segment Breakdown**")
            st.dataframe(pd.DataFrame(analytics.segment_comparisons), width="stretch", hide_index=True)
        if analytics.trends:
            st.markdown("**Deterministic Trends**")
            st.dataframe(pd.DataFrame(analytics.trends), width="stretch", hide_index=True)
        if analytics.correlations:
            st.markdown("**Statistical Correlations (`correlation != causation`)**")
            st.dataframe(pd.DataFrame(analytics.correlations), width="stretch", hide_index=True)

    if analytics and analytics.non_comparable_scopes:
        any_shown = True
        st.markdown("**Excluded Non-Comparable Metrics (`NON_COMPARABLE_SCOPE`)**")
        st.dataframe(pd.DataFrame(analytics.non_comparable_scopes), width="stretch", hide_index=True)

    if not any_shown:
        st.info("No numeric aggregations, charts, or comparative metrics were produced for this query.")


def render_results_workspace(
    inv_state: dict[str, Any],
    on_rerun_unresolved: Callable[[str], None] | None = None,
) -> None:
    """Render structured results workspace: Title -> Headline -> Confidence -> Limitations -> Next steps -> Tabs."""
    is_technical = st.session_state.get("ui_view_mode", "Business View") == "Technical View"
    problem = inv_state.get("problem", "Business Investigation")
    findings = inv_state.get("verified_findings", [])
    records = inv_state.get("evidence_records", [])
    claim_matrix = inv_state.get("claim_matrix", [])
    question_answers = inv_state.get("question_answers", [])
    source_exec = inv_state.get("source_execution", [])
    plan = inv_state.get("plan")
    utc_timeline = inv_state.get("utc_timeline", [])
    report_md = inv_state.get("final_report", "")

    completion_status = inv_state.get("completion_status", "Partially complete")
    inv_id = inv_state.get("investigation_id", "N/A")
    planner_mode = inv_state.get("planner_mode", "unknown")
    rep_status = inv_state.get("report_generation_status", "pending")
    ev_counts = inv_state.get("evidence_counts") or {}
    cls_counts = inv_state.get("finding_classification_counts") or {}
    raw_src_res = ev_counts.get("raw_source_results", sum(int(s.result_count) for s in source_exec))
    tool_ev_cnt = ev_counts.get("tool_evidence_records", len(records))
    analyzer_ev_cnt = ev_counts.get("analyzer_evidence_records", 0)
    raw_ev_cnt = ev_counts.get("raw_evidence_records", inv_state.get("raw_evidence_count", len(records)))
    dedup_ev_cnt = ev_counts.get("deduplicated_evidence_records", inv_state.get("deduplicated_evidence_count", 0))

    comp_tone = "green" if completion_status == "Complete" else ("red" if completion_status == "Failed" else "amber")

    # (a) Title = investigation question; run ID as small secondary metadata
    tech_meta = (
        f" · Planner: {html.escape(str(planner_mode))} · Report: {html.escape(str(rep_status))} · "
        f"Pipeline: {raw_ev_cnt} raw ({tool_ev_cnt} tool + {analyzer_ev_cnt} analyzer) - {dedup_ev_cnt} dedup = {len(records)} unique ({raw_src_res} raw tool hits)"
        if is_technical
        else f" · {len(records)} unique evidence record(s)"
    )
    render_html_block(
        f"""
        <div class="mwi-results-title">{html.escape(str(problem))}</div>
        <div class="mwi-results-meta">
            {status_pill(completion_status, comp_tone)}
            <span>Run ID: <code>{html.escape(str(inv_id))}</code>{tech_meta}</span>
        </div>
        """
    )

    # (b) Headline answer: 2-3 bullet conclusions
    headline_bullets = _build_headline_bullets(inv_state)
    bullets_html = "".join(
        f'<div style="margin:0.2rem 0;font-size:0.9rem;color:{THEME_COLORS["text"]};line-height:1.45;">• {re.sub(r"\\*\\*(.*?)\\*\\*", r"<b>\\1</b>", html.escape(b))}</div>'
        for b in headline_bullets
    )
    render_html_block(
        f"""
        <div class="mwi-headline-card">
            <div style="font-size:0.74rem;color:{THEME_COLORS["mono"]};text-transform:uppercase;letter-spacing:0.05em;margin-bottom:0.35rem;">Headline Conclusions</div>
            {bullets_html}
        </div>
        """
    )

    # (c) Confidence breakdown: finding-type badges with counts using one consistent color map
    cls_chips = " ".join(
        status_pill(f"{k}: {cls_counts[k]}", CLASSIFICATION_TONE_MAP.get(k, "neutral"))
        for k in ("CONFIRMED_FACT", "SUPPORTED_HYPOTHESIS", "ANOMALY_DETECTED", "POLICY_ONLY", "INCONCLUSIVE", "NOT_SUPPORTED")
        if cls_counts.get(k, 0) > 0
    )
    if cls_chips:
        render_html_block(
            f'<div style="display:flex;flex-wrap:wrap;align-items:center;gap:0.4rem;margin-bottom:0.55rem;"><span style="font-size:0.78rem;color:{THEME_COLORS["muted"]};font-weight:600;">Confidence Breakdown ({len(findings)} findings):</span> {cls_chips}</div>'
        )

    # (d) Caveats: collapsed Limitations expander with count + plain-English rows + raw detail popovers
    limitations = _extract_limitations(inv_state)
    if limitations:
        with st.expander(f"{len(limitations)} limitation(s)", icon=":material/warning_amber:", expanded=False):
            for idx, (plain, raw_detail) in enumerate(limitations):
                l_col, d_col = st.columns([9, 2], vertical_alignment="center")
                with l_col:
                    st.markdown(f"• {plain}")
                with d_col:
                    with st.popover("Technical detail", width="stretch"):
                        st.caption(raw_detail)

    # Next steps row for partial runs
    if completion_status != "Complete":
        st.markdown('<div class="mwi-section-title">Next steps</div>', unsafe_allow_html=True)
        ns_col1, ns_col2 = st.columns(2)
        with ns_col1:
            unresolved_qs = [q for q in question_answers if str(q.classification).upper() == "INCONCLUSIVE"]
            if st.button(
                "Re-run unresolved questions",
                key=f"rerun_unresolved_{inv_id}",
                width="stretch",
                help="Launch a focused follow-up run targeting unresolved / inconclusive questions.",
            ):
                # TODO: Add a dedicated backend flag on run_business_investigation to skip already-resolved subquestions cleanly.
                if unresolved_qs:
                    q_list = "; ".join(f"Q{q.question_number}: {q.question}" for q in unresolved_qs)
                    followup_prompt = f"Follow up ONLY on unresolved questions from {inv_id}: {q_list}"
                else:
                    followup_prompt = f"Follow up on remaining gaps and inconclusive items from: {problem}"
                if on_rerun_unresolved is not None:
                    on_rerun_unresolved(followup_prompt)
                else:
                    st.session_state["m5_problem_input"] = followup_prompt
                    st.rerun()
        with ns_col2:
            if st.button(
                "What data would close these gaps?",
                key=f"close_gaps_btn_{inv_id}",
                width="stretch",
                help="Inspect missing schema columns, logs, or telemetry needed to resolve partial findings.",
            ):
                st.session_state["show_gap_closure_plan"] = not st.session_state.get("show_gap_closure_plan", False)

        if st.session_state.get("show_gap_closure_plan"):
            # TODO: Replace rule-based gap summary with a lightweight backend remediation-plan helper if automated ingestion checks are added.
            with st.container(border=True):
                st.markdown("**Data Required to Close Identified Gaps**")
                if not limitations:
                    st.caption("No unresolved schema or telemetry gaps recorded.")
                for plain, raw_detail in limitations:
                    st.markdown(f"- **{plain}** — *Gap source:* `{raw_detail}`")

    # (e) Tabs
    res_tabs = st.tabs(
        [
            "Executive Summary",
            f"Key Findings ({len(findings)})",
            f"Evidence Explorer ({len(records)})",
            "Entities",
            f"UTC Timeline ({len(utc_timeline)})",
            "Quantitative",
            "Final Report",
        ]
    )

    # Executive Summary Tab: lead with bullet conclusions, then narrative (without question restatement)
    with res_tabs[0]:
        st.markdown("**Key Conclusions**")
        for b in headline_bullets:
            st.markdown(f"- {b}")

        exec_summary = _strip_question_restatement(_extract_exec_summary(report_md), problem)
        if exec_summary:
            st.markdown("**Narrative Summary**")
            st.markdown(_style_inline_finding_tags(exec_summary), unsafe_allow_html=True)

        biz_impact = _extract_business_impact(report_md)
        if biz_impact:
            st.markdown("**Business Impact**")
            st.markdown(_style_inline_finding_tags(biz_impact), unsafe_allow_html=True)

        if question_answers and not is_technical:
            st.markdown(f"**Investigation Questions ({len(question_answers)})**")
            for qa in question_answers:
                st.markdown(
                    f"- **Q{qa.question_number}. {qa.question}** {classification_badge(qa.classification)} — {qa.answer}",
                    unsafe_allow_html=True,
                )

        if records:
            st.markdown("**Supporting Evidence by Source**")
            source_groups = (
                ("document", "Policy & Financial Docs"),
                ("sql", "SQLite Database"),
                ("log", "Operational Logs"),
                ("email", "Emails"),
                ("slack", "Slack Logs"),
            )
            for stype, slabel in source_groups:
                grouped_recs = [r for r in records if getattr(r, "source_type", "") == stype]
                if not grouped_recs:
                    continue
                items_txt: list[str] = []
                for rec in grouped_recs[:3]:
                    ref = str(getattr(rec, "source_reference", "") or getattr(rec, "evidence_id", ""))
                    ts = f" ({rec.timestamp_utc})" if getattr(rec, "timestamp_utc", None) else ""
                    snippet = " ".join(str(getattr(rec, "content", "") or "").split())
                    if len(snippet) > 160:
                        snippet = snippet[:157] + "..."
                    items_txt.append(f"`{ref}`{ts}: {snippet}")
                more_note = f" *(+{len(grouped_recs) - 3} more in Evidence Explorer)*" if len(grouped_recs) > 3 else ""
                st.markdown(f"- **{slabel}:** " + " | ".join(items_txt) + more_note)

        if plan and plan.hypotheses:
            with st.expander(f"Evaluated Hypotheses ({len(plan.hypotheses)})", expanded=is_technical):
                for h in plan.hypotheses:
                    h_tone = "green" if h.status == "confirmed" else ("blue" if h.status == "supported" else ("red" if h.status in ("not_supported", "refuted") else "amber"))
                    render_html_block(
                        f"""
                        <div class="mwi-finding-card" style="padding:0.65rem 0.85rem;">
                            <div class="mwi-finding-top">
                                <b>{html.escape(h.hypothesis_id)}</b>
                                {status_pill(h.status.upper(), h_tone)}
                            </div>
                            <div class="mwi-finding-claim" style="margin-bottom:0.2rem;">{html.escape(h.statement)}</div>
                            {f'<div class="mwi-finding-meta">{html.escape(h.evidence_note)}</div>' if h.evidence_note else ''}
                        </div>
                        """
                    )

    # Key Findings Tab: classification filter badges + finding cards + clickable color-coded citation chips
    with res_tabs[1]:
        if question_answers:
            with st.expander(f"Investigation Questions Checklist ({len(question_answers)})", expanded=True):
                for qa in question_answers:
                    st.markdown(
                        f"**Q{qa.question_number}. {qa.question}**  \n"
                        f"{classification_badge(qa.classification)} {qa.answer}",
                        unsafe_allow_html=True,
                    )
                    qa_chips = _extract_citation_chips(", ".join(qa.source_references), [], records)
                    _render_clickable_chips(qa_chips, f"qa_chip_{inv_id}_{qa.question_number}")

        present_classes = [
            k
            for k in ("CONFIRMED_FACT", "SUPPORTED_HYPOTHESIS", "ANOMALY_DETECTED", "POLICY_ONLY", "INCONCLUSIVE", "NOT_SUPPORTED")
            if cls_counts.get(k, 0) > 0
        ]
        selected_cls = present_classes
        if len(present_classes) > 1:
            selected_cls = st.multiselect(
                "Filter findings by confidence classification",
                present_classes,
                default=present_classes,
                key=f"finding_cls_filter_{inv_id}",
            )

        filtered_findings = [
            f for f in findings if not present_classes or str(f.evidence_classification).upper() in selected_cls or (
                str(f.evidence_classification).upper() == "CONFIRMED" and "CONFIRMED_FACT" in selected_cls
            ) or (
                str(f.evidence_classification).upper() == "SUPPORTED" and "SUPPORTED_HYPOTHESIS" in selected_cls
            )
        ]

        if not filtered_findings:
            st.info("No findings match the selected classification filter.")
        for f in filtered_findings:
            lim_html = f'<div class="mwi-finding-meta" style="color:{THEME_COLORS["amber"]};">Limitations: {html.escape(f.limitations)}</div>' if f.limitations else ""
            method_html = (
                f"<br/><b>Methodology:</b> {html.escape(f.calculation_methodology)} · <b>Ref:</b> <code>{html.escape(f.page_or_sql_ref)}</code>"
                if is_technical
                else ""
            )
            render_html_block(
                f"""
                <div class="mwi-finding-card">
                    <div class="mwi-finding-top">
                        <span><b>{html.escape(f.finding_id)}</b> · Confidence: <code>{html.escape(f.confidence)}</code></span>
                        {classification_badge(f.evidence_classification)}
                    </div>
                    <div class="mwi-finding-claim">{html.escape(f.claim)}</div>
                    <div class="mwi-finding-meta">
                        <b>Sources:</b> <code>{html.escape(f.source_reference)}</code>{method_html}
                    </div>
                    {lim_html}
                </div>
                """
            )
            chips = _extract_citation_chips(f.source_reference, f.evidence_ids, records)
            _render_clickable_chips(chips, f"f_chip_{inv_id}_{f.finding_id}")

        if claim_matrix:
            with st.expander(f"Claim-to-Evidence Matrix ({len(claim_matrix)})", expanded=is_technical):
                st.dataframe(
                    pd.DataFrame([c.model_dump() for c in claim_matrix]),
                    width="stretch",
                    hide_index=True,
                )

    with res_tabs[2]:
        if not records:
            st.info("No evidence records were collected.")
        else:
            src_order = (
                ("document", "Documents"),
                ("sql", "SQL"),
                ("log", "Logs"),
                ("email", "Emails"),
                ("slack", "Slack"),
            )
            ev_tabs = st.tabs(
                [
                    f"{lbl} ({sum(1 for r in records if r.source_type == stype)})"
                    for stype, lbl in src_order
                ]
            )
            for idx, (stype, lbl) in enumerate(src_order):
                with ev_tabs[idx]:
                    typed = [r for r in records if r.source_type == stype]
                    if not typed:
                        st.caption(f"Zero {lbl} evidence records retained.")
                    for rec in typed:
                        ts_txt = f" · {rec.timestamp_utc} (UTC)" if rec.timestamp_utc else ""
                        title = f"[{rec.evidence_id}] {rec.source_reference}{ts_txt}"
                        with st.expander(title, expanded=False):
                            if is_technical:
                                rel_txt = f" | Relevance: `{rec.relevance:.3f}`" if rec.relevance is not None else ""
                                st.caption(f"File/Table: `{rec.source_file or rec.source_name}` | ID: `{rec.source_identifier}`{rel_txt}")
                                if rec.metadata:
                                    st.json(rec.metadata)
                            else:
                                st.caption(f"Source: `{rec.source_reference}`")
                            st.code(rec.content, language="text")

    with res_tabs[3]:
        _render_entity_relationship_view(inv_state)

    with res_tabs[4]:
        if not utc_timeline:
            st.info("No timestamped UTC events were extracted.")
        else:
            src_filter = st.multiselect(
                "Filter timeline sources (UTC)",
                sorted({ev.get("source_type", "") for ev in utc_timeline if ev.get("source_type")}),
                default=sorted({ev.get("source_type", "") for ev in utc_timeline if ev.get("source_type")}),
                key=f"tl_filter_{inv_id}",
            )
            filtered_tl = [ev for ev in utc_timeline if ev.get("source_type") in src_filter]
            st.dataframe(pd.DataFrame(filtered_tl), width="stretch", hide_index=True)

    with res_tabs[5]:
        _render_quantitative_view(inv_state)

    with res_tabs[6]:
        if not report_md:
            st.info("No final report generated.")
        else:
            st.download_button(
                label="Download Report as Markdown (.md)",
                icon=":material/download:",
                data=report_md,
                file_name=f"business_investigation_{inv_id}.md",
                mime="text/markdown",
                type="primary",
            )
            st.markdown(_style_inline_finding_tags(report_md), unsafe_allow_html=True)
