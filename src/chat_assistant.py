from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from src.config import PROJECT_ROOT, Settings
from src.llm import build_chat_model, is_transient_capacity_error, message_text
from src.orchestrator import run_orchestrator
from src.orchestrator_schemas import EvidenceRecord, OrchestratorState, SqlQueryOutput
from src.privacy import redact_pii
from src.tools import build_evidence_records, search_documents, search_emails_tool, search_logs_tool, search_slack_tool

_RETRIEVAL_LOGGER = logging.getLogger("mwi.retrieval_debug")

_QUERY_CACHE_MAX = 64
_QUERY_CACHE_TTL_S = 1800.0
_CACHE_LOCK = threading.Lock()
_CACHE_EPOCH = 0
_RETRIEVAL_CACHE: OrderedDict[str, tuple[float, OrchestratorState]] = OrderedDict()
_ANSWER_CACHE: OrderedDict[str, tuple[float, str]] = OrderedDict()
_CACHE_STATS: dict[str, int] = {"retrieval_hits": 0, "retrieval_misses": 0, "answer_hits": 0, "answer_misses": 0}
_CACHE_ENABLED_CTX: ContextVar[bool | None] = ContextVar("mwi_query_cache_enabled", default=None)


@contextmanager
def query_cache_scope(enabled: bool):
    """Temporarily override query cache enablement without altering caller signatures."""
    token = _CACHE_ENABLED_CTX.set(bool(enabled))
    try:
        yield
    finally:
        _CACHE_ENABLED_CTX.reset(token)


def _is_query_cache_enabled(use_cache: bool) -> bool:
    ctx_val = _CACHE_ENABLED_CTX.get()
    if ctx_val is False:
        return False
    return bool(use_cache) and os.getenv("DISABLE_QUERY_CACHE", "").strip() != "1"

# Verbatim system prompt template enforcing the structured Answer + Supporting Evidence output format.
ANSWER_PROMPT_TEMPLATE = """You are the answer writer for MWI Intelligence, a multi-source investigation assistant. Answer the user's question using ONLY the retrieved evidence provided. Follow the output format below exactly.

OUTPUT FORMAT

Line 1: "Answer:" followed by bullets. No preamble, no restating the question, no closing remarks.

Answer:
• <Label>: <direct answer, with the key specifics: names, IDs, amounts, dates>
• <Label>: ...
(Use 2-4 bullets. Choose labels that match what the question asks, e.g. Creator / Amount Paid / Approved By, or Exposed Bucket / Files Inside / Security Standard Violated. Every part of the question must get its own bullet.)

Supporting Evidence:
• <Source type>: <IDs and the specific facts they confirm>
(One bullet per source type actually used, in this order when present: Policy & Financial Docs, SQLite Database, Emails, Slack Logs, Cloud Audit Log / System Logs. Skip source types that returned nothing relevant.)

RULES
1. Cite precisely. Documents as filename + page (#p2), database rows as table:ID (creators:CR-208, payouts:PAY-8801) with the exact field values used, emails as EM-xxxx with UTC time and sender, Slack as SL-xxxx (ranges allowed, e.g. SL-0158–SL-0159) with channel and date, log evidence as filename + line numbers.
2. Use ₹ and Indian digit grouping (₹4,20,000). Use UTC timestamps in ISO format (2026-10-05T10:00:00Z). Show derivations when relevant (gross, fee percent, net).
3. Never invent IDs, amounts, names, or line numbers. If a requested detail is not in the evidence, write "UNAVAILABLE" for that item and say what is missing in one short clause.
4. If sources conflict, state the conflict inside the relevant bullet and name both sources.
5. Use plain characters (≥, ₹, –). No LaTeX, no markdown headers, no tables. Keep the whole answer under about 250 words.
6. Each bullet is one to three sentences.
7. For follow-up questions, use the conversation history only to resolve references (e.g. "those", "the second one"). Facts must still come from the retrieved evidence.
8. Include one Supporting Evidence bullet for every source type present in the retrieved evidence. Do not omit a source type that contains relevant chunks.
9. Include the specific facts that make the case: reasons, thresholds, rates, and numbers (for example watch hours vs the minimum, fee percentage, and the stated reason for an exception) rather than a summary.
10. Label every bullet. The first bullet must also start with a label (for example 'Creator:'), followed by a one-sentence bold direct answer under 20 words.
11. Use the terms the question uses (for example 'paid' and 'approved') when stating the answer.
12. Give each part of a multi-part question its own bullet. Do not combine two claims in one bullet (for example, keep RTMP reliability and payouts separate).
13. Distinguish confirmed facts from inference. If a conclusion rests on the absence of evidence or on an alternative explanation, say so explicitly (for example, 'No evidence links X to Y; the logs attribute Z to W').

EXAMPLE 1

Question: Which creator received a major Q3 payout despite failing mandatory onboarding requirements? How much was paid, and who approved it?

Answer:
• Creator: AetherStream (CR-208), who failed mandatory onboarding because their KYC status was stuck in PENDING (due to a PINcode/OCR mismatch between their PAN card and bank passbook), despite exceeding the 10,000 watch-hour minimum with 48,200 Q3 watch hours.
• Amount Paid: ₹4,20,000 net (₹6,00,000 gross minus a ₹1,80,000 platform fee at the 30% Partner cut) via payout PAY-8801 on October 5, 2026.
• Approved By: Finance Lead Priya Sharma (EMP-040), following an exception request from Account Manager Arjun Sen (EMP-031) ahead of the Diwali rush.
Supporting Evidence:
• Policy & Financial Docs: MWI_Creator_Monetization_Policy_v4.pdf (#p1–#p3) enforces kyc_status = 'VERIFIED' and ≥ 10,000 watch hours; Q3_2026_Financial_Summary.pdf (#p2) records CR-208 as pending KYC OCR.
• SQLite Database: creators:CR-208 confirms kyc_status='PENDING' (watch_hours_q3=48200), while payouts:PAY-8801 shows status='PAID', gross_inr=600000.0, platform_fee_inr=180000.0, net_inr=420000.0, approved_by='EMP-040', and paid_at='2026-10-05T10:00:00Z'.
• Emails: EM-0013 (09:15:00Z, arjun.sen@mwi.in) requests the exception payout; EM-0014 (10:05:00Z, priya.sharma@mwi.in) confirms releasing PAY-8801 despite the PENDING KYC status.
• Slack Logs: SL-0158–SL-0159 (Sept 19, #creator-partnerships) flag the blurry PAN keeping CR-208 in PENDING, and SL-0196–SL-0198 (Oct 5) confirm EMP-040 pushed PAY-8801 through in a rush batch.

EXAMPLE 2

Question: Which cloud storage bucket caused the PII and SDK exposure? What files were inside it, and which security standard did it violate?

Answer:
• Exposed Bucket: s3://mwi-staging-webrtc-sdk-01, whose access permissions were misconfigured to public-read, allowing unauthenticated downloads from the open internet.
• Files Inside: webrtc_sdk_v3_internal.tar.gz (48,219,040 bytes), an internal software package; payout_ledger_q3_2026.csv, a spreadsheet containing real creator earnings, creator metadata, and RTMP stream routing tokens.
• Security Standard Violated: Section 4.2 (Non-production environment isolation and PII egress controls) of MWI's Cloud Configuration Standard, which prohibits public-read ACLs and forbids storing live/production creator PII inside non-production staging environments.
Supporting Evidence:
• Policy Document: Cloud_Configuration_Standard.pdf (#p2) establishes Section 4.2 banning public-read ACLs and production PII in staging.
• Cloud Audit Log: cloud_acl_audit.json records the PUT_BUCKET_ACL change to public-read (line 7108) and 45 anonymous external GET_OBJECT requests downloading both files (lines 7219–7268).
• Slack & Emails: SL-0318, SL-0346, EM-0041, and EM-0048 explicitly name the bucket URI s3://mwi-staging-webrtc-sdk-01 along with webrtc_sdk_v3_internal.tar.gz and payout_ledger_q3_2026.csv.

NOW ANSWER

Conversation so far (for resolving references only):
{history}

Retrieved evidence:
{evidence}

Question:
{question}
"""

_TABLE_PK_COLUMNS: tuple[tuple[str, str], ...] = (
    ("creators", "creator_id"),
    ("payouts", "payout_id"),
    ("employees", "emp_id"),
    ("agencies", "agency_id"),
    ("dmca_strikes", "strike_id"),
    ("fraud_overrides", "override_id"),
    ("incidents", "incident_id"),
    ("projects", "project_id"),
    ("role_permissions", "perm_id"),
    ("transactions", "txn_id"),
)

_DOC_CITE_RE = re.compile(
    r"\b([A-Za-z0-9_.-]+\.(?:pdf|docx|md))(?:\s*\(?\s*(#p\d+(?:\s*[–-]\s*#?p\d+)?)\s*\)?)?",
    re.IGNORECASE,
)
_EM_RANGE_CITE_RE = re.compile(r"\bEM-(\d{4})(?:\s*[–-]\s*(?:EM-)?(\d{4}))?\b")
_SL_RANGE_CITE_RE = re.compile(r"\bSL-(\d{4})(?:\s*[–-]\s*(?:SL-)?(\d{4}))?\b")
_PAY_RANGE_CITE_RE = re.compile(r"\bPAY-(\d{4})(?:\s*[–-]\s*(?:PAY-)?(\d{4}))?\b")
_CR_CITE_RE = re.compile(r"\bCR-(\d{3})\b")
_STR_CITE_RE = re.compile(r"\bSTR-(\d{3})\b")
_INC_CITE_RE = re.compile(r"\b(INC-\d{4}-\d{3})\b")
_LOG_FILE_CITE_RE = re.compile(
    r"\b([A-Za-z0-9_.-]+\.(?:json|csv|log))(?:\s*(?:\(|,)?\s*lines?\s+(\d+(?:\s*[–-]\s*\d+)?)\s*\)?)?",
    re.IGNORECASE,
)
_STANDALONE_LINE_RE = re.compile(r"\(\s*lines?\s+(\d+(?:\s*[–-]\s*\d+)?)\s*\)", re.IGNORECASE)

_INLINE_CODE_SPLIT_RE = re.compile(r"(`[^`]+`)")
_EMAIL_ADDR_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_SLACK_CH_RE = re.compile(r"(^|[\s(,:])#{1,2}([a-z][a-z0-9_-]{2,})\b")
_ANSWER_HEADER_RE = re.compile(r"^\s*(?:#{1,4}\s*)?\*{0,2}Answer\*{0,2}\s*:\s*\*{0,2}(.*)$", re.IGNORECASE)
_EVIDENCE_HEADER_RE = re.compile(r"^\s*(?:#{1,4}\s*)?\*{0,2}Supporting\s+Evidence\*{0,2}\s*:\s*\*{0,2}(.*)$", re.IGNORECASE)
_JSON_LIST_RE = re.compile(r"\[.*\]", re.DOTALL)


class _RetrievalOnlySynthesisLLM:
    """No-op synthesis stub so run_orchestrator runs unchanged retrieval without wasting a synthesis LLM call."""

    def invoke(self, _messages):
        class _Resp:
            content = ""

        return _Resp()


def _raw_chunk_text(content: Any) -> str:
    """Extract raw streaming delta text WITHOUT stripping whitespace/newlines."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return "" if content is None else str(content)


def build_answer_prompt(question: str, evidence: str, history: str) -> str:
    """Fill the strict MWI answer template using formatted evidence chunks and recent conversation history."""
    clean_history = (history or "").strip() or "None (first turn in conversation)."
    clean_evidence = (evidence or "").strip() or "No supporting evidence records were retrieved."
    return ANSWER_PROMPT_TEMPLATE.format(
        history=clean_history,
        evidence=clean_evidence,
        question=(question or "").strip(),
    )


def format_conversation_history(messages: list[dict[str, Any]], max_messages: int = 8) -> str:
    """Format the most recent 6-10 chat messages for reference resolution without injecting stale facts."""
    if not messages:
        return "None."
    window = [m for m in messages if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()][-max_messages:]
    if not window:
        return "None."
    lines: list[str] = []
    for msg in window:
        role_label = "User" if msg["role"] == "user" else "Assistant"
        text = " ".join(str(msg["content"]).split())
        if len(text) > 500:
            text = text[:497] + "..."
        lines.append(f"{role_label}: {text}")
    return "\n".join(lines)


def build_retrieval_question(question: str, messages: list[dict[str, Any]], max_messages: int = 8) -> str:
    """Include recent chat context when asking follow-ups since run_orchestrator takes a single prompt string."""
    # TODO: Add a first-class conversation_history parameter to run_orchestrator instead of packing context into the question string.
    clean_q = (question or "").strip()
    prior_history = format_conversation_history(messages, max_messages=max_messages)
    if prior_history == "None.":
        return clean_q
    return (
        f"Conversation context (resolve references like 'those', 'they', 'that creator', 'that bucket' from this context):\n"
        f"{prior_history}\n\n"
        f"Follow-up question to investigate:\n{clean_q}"
    )


def _format_sql_row_labels(row: dict[str, Any], table_names: list[str], fallback_ref: str) -> str:
    labels: list[str] = []
    seen: set[str] = set()
    tbl_set = {t.split(".")[-1] for t in table_names} if table_names else set()
    for tbl, pk_col in _TABLE_PK_COLUMNS:
        if tbl_set and tbl not in tbl_set:
            continue
        val = row.get(pk_col)
        if val is not None and str(val).strip():
            lbl = f"{tbl}:{val}"
            if lbl not in seen:
                seen.add(lbl)
                labels.append(lbl)
    if labels:
        return " | ".join(labels)
    return fallback_ref.strip("[]").replace("SQL: ", "") or "database:row"


def _extract_email_header_field(content: str, prefix: str) -> str:
    for line in content.splitlines():
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    return ""


_ENTITY_TOKEN_RE = re.compile(
    r"\b(?:CR|PAY|EMP|STR|OVR|AG|INC|PRJ|VWR)-\d+(?:-\d+)?\b|\bs3://[A-Za-z0-9._/-]+|\bmwi-[A-Za-z0-9._-]+"
)


def build_evidence_items_and_text(
    records: list[EvidenceRecord],
    sql_result: SqlQueryOutput | None = None,
    max_sql_rows: int = 15,
) -> tuple[list[dict[str, Any]], str]:
    """Build structured source records and matching labeled text chunks in one unified pass."""
    blocks: list[str] = []
    structured_sources: list[dict[str, Any]] = []
    seen_source_ids: dict[tuple[str, str], int] = {}

    def _add_source(entry: dict[str, Any]) -> None:
        key = (entry["type"], entry["id"].lower())
        if key in seen_source_ids:
            # Append distinct excerpt lines when the same table:PK spans multiple returned rows.
            idx = seen_source_ids[key]
            existing = structured_sources[idx]
            if entry["excerpt"] not in existing["excerpt"]:
                existing["excerpt"] = f"{existing['excerpt']}\n\n{entry['excerpt']}"
            return
        seen_source_ids[key] = len(structured_sources)
        structured_sources.append(entry)

    if sql_result and sql_result.status == "ok" and sql_result.rows:
        tbl_set = {t.split(".")[-1] for t in sql_result.table_names} if sql_result.table_names else set()
        rows_to_use = list(sql_result.rows)
        if len(rows_to_use) > max_sql_rows:
            # Prioritize rows whose entities corroborate retrieved Doc/Email/Slack/Log chunks.
            corroborated_tokens = {
                tok.lower()
                for rec in records
                if rec.source_type != "sql"
                for tok in _ENTITY_TOKEN_RE.findall(rec.content)
            }
            if corroborated_tokens:
                rows_to_use.sort(
                    key=lambda r: -sum(
                        1
                        for v in r.values()
                        if v is not None and str(v).strip().lower() in corroborated_tokens
                    )
                )
        for row in rows_to_use[:max_sql_rows]:
            lbl = _format_sql_row_labels(row, sql_result.table_names, "[SQL: query]")
            fields = ", ".join(f"{k}={v!r}" for k, v in row.items() if v is not None)
            blocks.append(f"[SQL {lbl}] {fields}")

            ts_val = (
                row.get("paid_at")
                or row.get("created_at")
                or row.get("issued_at")
                or row.get("detected_at")
                or row.get("updated_at")
            )
            matched_row_pk = False
            for tbl, pk_col in _TABLE_PK_COLUMNS:
                if tbl_set and tbl not in tbl_set and pk_col not in ("creator_id", "payout_id", "strike_id", "incident_id"):
                    continue
                val = row.get(pk_col)
                if val is not None and str(val).strip():
                    sid = str(val).strip()
                    matched_row_pk = True
                    _add_source(
                        {
                            "id": sid,
                            "type": "sql",
                            "title": f"{tbl}:{sid}",
                            "timestamp": str(ts_val) if ts_val else None,
                            "meta": {
                                "table": tbl if (not tbl_set or tbl in tbl_set) else next(iter(tbl_set)),
                                "primary_key": pk_col,
                                "sql": sql_result.sql,
                                "columns": {k: v for k, v in row.items() if v is not None},
                            },
                            "excerpt": f"SQL: {sql_result.sql}\nRow ({tbl}:{sid}): {fields}",
                        }
                    )
            if not matched_row_pk:
                first_tbl = next(iter(tbl_set), "database")
                row_id = f"{first_tbl}:row"
                _add_source(
                    {
                        "id": row_id,
                        "type": "sql",
                        "title": row_id,
                        "timestamp": str(ts_val) if ts_val else None,
                        "meta": {"table": first_tbl, "sql": sql_result.sql, "columns": dict(row)},
                        "excerpt": f"SQL: {sql_result.sql}\nRow: {fields}",
                    }
                )

    for rec in records:
        if rec.source_type == "document":
            meta = rec.metadata or {}
            page = meta.get("page")
            section = meta.get("section")
            loc = f" #p{page}" if page is not None else (f" #{section}" if section else "")
            fname = rec.source_file or rec.source_name or "document"
            doc_id = f"{fname}#p{page}" if page is not None else (f"{fname}#{section}" if section else fname)
            body = " ".join(str(rec.content or "").split())[:1200]
            blocks.append(f"[DOC {fname}{loc}] {body}")
            _add_source(
                {
                    "id": doc_id,
                    "type": "doc",
                    "title": f"{fname} (Page {page})" if page is not None else doc_id,
                    "timestamp": None,  # Document vector chunks do not carry ingestion timestamps.
                    "meta": {"file": fname, "page": page, "section": section, "score": meta.get("score")},
                    "excerpt": str(rec.content or ""),
                }
            )
        elif rec.source_type == "sql":
            if sql_result and sql_result.status == "ok" and sql_result.rows:
                continue  # Already expanded per-row cleanly above.
            ident = rec.source_identifier or rec.source_reference.strip("[]").replace("SQL: ", "")
            body = " ".join(str(rec.content or "").split())[:1200]
            blocks.append(f"[SQL {ident}] {body}")
            tbl_name = ident.split(":", 1)[0] if ":" in ident else (rec.source_name or "database")
            short_id = ident.split(":", 1)[-1] if ":" in ident else ident
            _add_source(
                {
                    "id": short_id,
                    "type": "sql",
                    "title": ident,
                    "timestamp": rec.timestamp_utc,
                    "meta": {"table": tbl_name, "sql": (rec.metadata or {}).get("sql")},
                    "excerpt": str(rec.content or ""),
                }
            )
        elif rec.source_type == "email":
            meta = rec.metadata or {}
            em_id = str(meta.get("email_id") or rec.source_identifier or rec.evidence_id)
            ts = rec.timestamp_utc or "UTC unavailable"
            sender = str(meta.get("sender") or _extract_email_header_field(rec.content, "Thread:") or "unknown")
            subject = _extract_email_header_field(rec.content, "Subject:") or em_id
            body = " ".join(str(rec.content or "").split())[:1200]
            blocks.append(f"[EMAIL {em_id} | {ts} | {sender}] {body}")
            _add_source(
                {
                    "id": em_id,
                    "type": "email",
                    "title": subject,
                    "timestamp": rec.timestamp_utc,
                    "meta": {
                        "sender": sender,
                        "recipients": meta.get("recipients"),
                        "thread_id": meta.get("thread_id"),
                        "attachments": meta.get("attachments") or [],
                    },
                    "excerpt": str(rec.content or ""),
                }
            )
        elif rec.source_type == "slack":
            meta = rec.metadata or {}
            sl_id = str(meta.get("message_id") or rec.source_identifier or rec.evidence_id)
            raw_channel = str(meta.get("channel") or "#unknown").strip()
            channel = f"#{raw_channel.lstrip('#')}" if raw_channel else "#unknown"
            date_part = (rec.timestamp_utc or "")[:10] or "date unavailable"
            author = str(meta.get("author") or "")
            emp_id = str(meta.get("emp_id") or "")
            who = f"{author} ({emp_id}): " if author and emp_id else (f"{author}: " if author else "")
            text_only = rec.content.split(":\n", 1)[-1] if ":\n" in rec.content else rec.content
            body = " ".join(text_only.split())[:1000]
            blocks.append(f"[SLACK {sl_id} | {channel} | {date_part}] {who}{body}")
            _add_source(
                {
                    "id": sl_id,
                    "type": "slack",
                    "title": f"{channel} · {author}" if author else channel,
                    "timestamp": rec.timestamp_utc,
                    "meta": {
                        "channel": channel,
                        "author": author or None,
                        "emp_id": emp_id or None,
                        "thread_ts": meta.get("thread_ts"),
                    },
                    "excerpt": str(rec.content or ""),
                }
            )
        elif rec.source_type == "log":
            meta = rec.metadata or {}
            fname = str(rec.source_file or rec.source_name or "log")
            line_no = meta.get("line_number")
            loc = f" line {line_no}" if line_no is not None else ""
            lid = f"{fname}:{line_no}" if line_no is not None else fname
            ts = f"({rec.timestamp_utc}) " if rec.timestamp_utc else ""
            body = " ".join(str(rec.content or "").split())[:900]
            blocks.append(f"[LOG {fname}{loc}] {ts}{body}")
            _add_source(
                {
                    "id": lid,
                    "type": "log",
                    "title": f"{fname} · line {line_no}" if line_no is not None else fname,
                    "timestamp": rec.timestamp_utc,
                    "meta": {
                        "file": fname,
                        "lines": line_no,
                        "event_type": meta.get("event_type"),
                        "actor_ip": meta.get("actor_ip"),
                        "resource": meta.get("resource"),
                    },
                    "excerpt": str(rec.content or ""),
                }
            )

    formatted_text = "\n".join(blocks) if blocks else "No supporting evidence records were retrieved."
    return structured_sources, formatted_text


def build_structured_sources(
    records: list[EvidenceRecord],
    sql_result: SqlQueryOutput | None = None,
    max_sql_rows: int = 25,
) -> list[dict[str, Any]]:
    """Build normalized source records with id, type, title, timestamp, meta, and excerpt."""
    sources, _ = build_evidence_items_and_text(records, sql_result=sql_result, max_sql_rows=max_sql_rows)
    return sources


def format_evidence_chunks(
    records: list[EvidenceRecord],
    sql_result: SqlQueryOutput | None = None,
    max_sql_rows: int = 15,
) -> str:
    """Format multi-source EvidenceRecord items into consistently labeled chunks for build_answer_prompt."""
    _, formatted_text = build_evidence_items_and_text(records, sql_result=sql_result, max_sql_rows=max_sql_rows)
    return formatted_text


def _format_source_labels(records: list[EvidenceRecord], sql_result: SqlQueryOutput | None = None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    if sql_result and sql_result.row_citations:
        for cite in sql_result.row_citations[:12]:
            if cite not in seen:
                seen.add(cite)
                out.append(cite)
    for rec in records:
        ref = rec.source_reference or rec.evidence_id
        if ref not in seen:
            seen.add(ref)
            out.append(ref)
    return out


def _collect_limitations(state: OrchestratorState, answer_text: str) -> list[str]:
    """Collect genuine tool errors or missing-evidence warnings without surfacing noise on complete runs."""
    items: list[str] = []
    for err in state.get("errors", []):
        if str(err).strip():
            items.append(str(err).strip())
    for tool_name, status in (state.get("tool_status") or {}).items():
        if status == "error":
            items.append(f"Tool '{tool_name}' encountered an execution error.")
    analysis = state.get("analysis")
    missing_info = list(getattr(analysis, "missing_information", []) or []) if analysis else []
    if "UNAVAILABLE" in (answer_text or "").upper():
        for msg in missing_info:
            if str(msg).strip():
                items.append(str(msg).strip())
        if not items:
            items.append("One or more requested details were marked UNAVAILABLE in the retrieved sources.")
    deduped: list[str] = []
    seen: set[str] = set()
    for it in items:
        low = it.lower()
        if low not in seen:
            seen.add(low)
            deduped.append(it)
    return deduped


def _expand_numeric_range(prefix: str, start_s: str, end_s: str | None, width: int = 4) -> list[str]:
    if not end_s:
        return [f"{prefix}{start_s}"]
    try:
        start_i = int(start_s)
        end_i = int(end_s)
    except ValueError:
        return [f"{prefix}{start_s}", f"{prefix}{end_s}"]
    if end_i < start_i or (end_i - start_i) > 50:
        return [f"{prefix}{start_s}", f"{prefix}{end_s}"]
    return [f"{prefix}{n:0{width}d}" for n in range(start_i, end_i + 1)]


def _expand_int_range(raw_span: str) -> list[int]:
    m = re.match(r"^\s*(\d+)(?:\s*[–-]\s*(\d+))?\s*$", raw_span)
    if not m:
        return []
    start_i = int(m.group(1))
    end_i = int(m.group(2)) if m.group(2) else start_i
    if end_i < start_i or (end_i - start_i) > 100:
        return [start_i, end_i]
    return list(range(start_i, end_i + 1))


def resolve_citations_in_text(
    answer_text: str,
    sources: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Parse IDs and file citations from text, expand ranges, and match against structured source records."""
    if not answer_text:
        return []
    src_list = [s for s in (sources or []) if isinstance(s, dict)]

    # Build fast lookup maps across retrieved source records.
    by_exact_id: dict[tuple[str, str], dict[str, Any]] = {}
    by_any_id: dict[str, dict[str, Any]] = {}
    docs_by_file: dict[str, list[dict[str, Any]]] = {}
    logs_by_file: dict[str, list[dict[str, Any]]] = {}

    for src in src_list:
        stype = str(src.get("type") or "")
        sid = str(src.get("id") or "")
        meta = src.get("meta") or {}
        if sid:
            by_exact_id[(stype, sid.lower())] = src
            by_any_id[sid.lower()] = src
        if stype == "doc":
            fname = str(meta.get("file") or sid.split("#", 1)[0]).lower()
            docs_by_file.setdefault(fname, []).append(src)
        elif stype == "log":
            fname = str(meta.get("file") or sid.split(":", 1)[0]).lower()
            logs_by_file.setdefault(fname, []).append(src)

    resolved: list[dict[str, Any]] = []
    seen_labels: set[tuple[str, str]] = set()

    def _add_resolved(
        label: str,
        ctype: str,
        ids: list[str],
        matched: list[dict[str, Any]],
        missing: list[str],
    ) -> None:
        key = (ctype, label.lower())
        if key in seen_labels:
            return
        seen_labels.add(key)
        resolved.append(
            {
                "label": label,
                "type": ctype,
                "ids": ids,
                "verified": len(matched) > 0,
                "matched_sources": matched,
                "missing_ids": missing,
            }
        )

    # 1. Documents (*.pdf / *.docx / *.md with optional #pN or #pA-#pB)
    for m in _DOC_CITE_RE.finditer(answer_text):
        fname = m.group(1)
        page_span = m.group(2)
        fname_l = fname.lower()
        if page_span:
            label = f"{fname} {page_span.strip()}"
            nums = _expand_int_range(re.sub(r"#?p", "", page_span, flags=re.IGNORECASE))
            target_ids = [f"{fname}#p{n}" for n in nums]
            matched: list[dict[str, Any]] = []
            missing: list[str] = []
            for tid in target_ids:
                hit = by_exact_id.get(("doc", tid.lower()))
                if hit:
                    matched.append(hit)
                else:
                    missing.append(tid)
            _add_resolved(label, "doc", target_ids, matched, missing)
        else:
            file_hits = docs_by_file.get(fname_l, [])
            _add_resolved(fname, "doc", [fname], file_hits, [] if file_hits else [fname])

    # 2. SQLite database IDs (CR-xxx, PAY-xxxx, STR-xxx)
    for m in _CR_CITE_RE.finditer(answer_text):
        cid = f"CR-{m.group(1)}"
        hit = by_exact_id.get(("sql", cid.lower())) or by_any_id.get(cid.lower())
        _add_resolved(cid, "sql", [cid], [hit] if hit else [], [] if hit else [cid])

    for m in _PAY_RANGE_CITE_RE.finditer(answer_text):
        ids = _expand_numeric_range("PAY-", m.group(1), m.group(2), width=4)
        label = f"PAY-{m.group(1)}–PAY-{m.group(2)}" if m.group(2) else ids[0]
        matched = [h for i in ids if (h := by_exact_id.get(("sql", i.lower())) or by_any_id.get(i.lower()))]
        missing = [i for i in ids if not (by_exact_id.get(("sql", i.lower())) or by_any_id.get(i.lower()))]
        _add_resolved(label, "sql", ids, matched, missing)

    for m in _STR_CITE_RE.finditer(answer_text):
        sid = f"STR-{m.group(1)}"
        hit = by_exact_id.get(("sql", sid.lower())) or by_any_id.get(sid.lower())
        _add_resolved(sid, "sql", [sid], [hit] if hit else [], [] if hit else [sid])

    # 3. Emails (EM-xxxx and ranges)
    for m in _EM_RANGE_CITE_RE.finditer(answer_text):
        ids = _expand_numeric_range("EM-", m.group(1), m.group(2), width=4)
        label = f"EM-{m.group(1)}–EM-{m.group(2)}" if m.group(2) else ids[0]
        matched = [h for i in ids if (h := by_exact_id.get(("email", i.lower())) or by_any_id.get(i.lower()))]
        missing = [i for i in ids if not (by_exact_id.get(("email", i.lower())) or by_any_id.get(i.lower()))]
        _add_resolved(label, "email", ids, matched, missing)

    # 4. Slack messages (SL-xxxx and ranges such as SL-0404-SL-0407)
    for m in _SL_RANGE_CITE_RE.finditer(answer_text):
        ids = _expand_numeric_range("SL-", m.group(1), m.group(2), width=4)
        label = f"SL-{m.group(1)}–SL-{m.group(2)}" if m.group(2) else ids[0]
        matched = [h for i in ids if (h := by_exact_id.get(("slack", i.lower())) or by_any_id.get(i.lower()))]
        missing = [i for i in ids if not (by_exact_id.get(("slack", i.lower())) or by_any_id.get(i.lower()))]
        _add_resolved(label, "slack", ids, matched, missing)

    # 5. Logs (*.json / *.csv / *.log with optional line N or trailing line ranges on same line)
    for raw_line in answer_text.splitlines():
        line_files = list(_LOG_FILE_CITE_RE.finditer(raw_line))
        if not line_files:
            continue
        active_file = line_files[0].group(1)
        matched_line_spans: set[tuple[int, int]] = set()
        for m in line_files:
            fname = m.group(1)
            line_span = m.group(2)
            fname_l = fname.lower()
            file_logs = logs_by_file.get(fname_l, [])
            if line_span:
                matched_line_spans.add(m.span())
                line_nums = _expand_int_range(line_span)
                target_ids = [f"{fname}:{ln}" for ln in line_nums]
                matched = [
                    s for s in file_logs
                    if (s.get("meta") or {}).get("lines") in line_nums
                ]
                matched.sort(key=lambda x: int((x.get("meta") or {}).get("lines") or 0))
                found_nums = {int((s.get("meta") or {}).get("lines") or -1) for s in matched}
                missing = [f"{fname}:{ln}" for ln in line_nums if ln not in found_nums]
                lbl = f"{fname} line {line_span.strip()}"
                _add_resolved(lbl, "log", target_ids, matched, missing)
            else:
                # Skip bare S3 object CSV names (like payout_ledger_q3_2026.csv) when retrieved inside logs/Slack as payloads rather than log files.
                is_payload_asset = fname_l not in logs_by_file and any(
                    fname_l in str(s.get("excerpt") or "").lower()
                    for s in src_list
                    if s.get("type") in ("log", "slack", "email", "doc")
                )
                if not is_payload_asset:
                    _add_resolved(fname, "log", [fname], file_logs, [] if file_logs else [fname])

        for sm in _STANDALONE_LINE_RE.finditer(raw_line):
            # Capture secondary '(lines 7219-7224)' / '(line 7275)' bound to active_file on that same bullet line.
            if any(a <= sm.start() and sm.end() <= b for a, b in matched_line_spans):
                continue
            line_span = sm.group(1)
            line_nums = _expand_int_range(line_span)
            file_logs = logs_by_file.get(active_file.lower(), [])
            matched = [
                s for s in file_logs
                if (s.get("meta") or {}).get("lines") in line_nums
            ]
            matched.sort(key=lambda x: int((x.get("meta") or {}).get("lines") or 0))
            found_nums = {int((s.get("meta") or {}).get("lines") or -1) for s in matched}
            missing = [f"{active_file}:{ln}" for ln in line_nums if ln not in found_nums]
            target_ids = [f"{active_file}:{ln}" for ln in line_nums]
            _add_resolved(f"{active_file} line {line_span.strip()}", "log", target_ids, matched, missing)

    # 6. Incident IDs (INC-xxxx-xxx) matched against SQL incidents or retrieved log/Slack/email excerpts
    for m in _INC_CITE_RE.finditer(answer_text):
        inc_id = m.group(1)
        direct = by_exact_id.get(("sql", inc_id.lower())) or by_any_id.get(inc_id.lower())
        if direct:
            _add_resolved(inc_id, str(direct.get("type") or "sql"), [inc_id], [direct], [])
            continue
        supporting = [
            s for s in src_list
            if re.search(rf"\b{re.escape(inc_id)}\b", str(s.get("excerpt") or ""), re.IGNORECASE)
        ]
        # Prefer operational log/slack evidence type when matching incident tags cleanly.
        ctype = str(supporting[0].get("type")) if supporting else "log"
        _add_resolved(inc_id, ctype, [inc_id], supporting[:5], [] if supporting else [inc_id])

    return resolved


def extract_answer_citations(answer_text: str) -> list[dict[str, str]]:
    """Backwards-compatible citation extractor returning minimal chip labels when no source list is given."""
    type_map = {"doc": "document", "sql": "sql", "email": "email", "slack": "slack", "log": "log"}
    return [
        {"label": c["label"], "source_type": type_map.get(c["type"], c["type"])}
        for c in resolve_citations_in_text(answer_text, [])
    ]


def _collect_focused_leads(records: list[EvidenceRecord], sql_res: SqlQueryOutput | None) -> list[str]:
    """Collect entity IDs/handles from SQL + top-ranked evidence (preferring entity IDs over generic EMP-xxx staff lists)."""
    tokens: list[str] = []
    seen: set[str] = set()

    def _push(val: str) -> None:
        v = str(val or "").strip()
        if v and v.lower() not in seen and len(tokens) < 8:
            seen.add(v.lower())
            tokens.append(v)

    if sql_res and sql_res.status == "ok" and sql_res.rows:
        for row in sql_res.rows[:2]:
            for key in ("creator_id", "handle", "payout_id", "strike_id", "incident_id"):
                if row.get(key):
                    _push(str(row[key]))

    # Sort documents ascending by pgvector cosine distance (lower=closer); sort keyword sources descending by score.
    doc_recs = sorted((r for r in records if r.source_type == "document"), key=lambda r: float(r.relevance) if r.relevance is not None else 9.9)
    other_recs = sorted((r for r in records if r.source_type in ("email", "slack", "log")), key=lambda r: -(float(r.relevance) if r.relevance is not None else 0.0))

    emp_candidates: list[str] = []
    for rec in [*other_recs, *doc_recs]:
        for m in _ENTITY_TOKEN_RE.findall(rec.content):
            if m.upper().startswith("EMP-"):
                emp_candidates.append(m)
            else:
                _push(m)
        # Also capture named entity handles written next to creator IDs, e.g. 'CR-208 (AetherStream)'.
        for handle in re.findall(r"\bCR-\d{3}\s*\(\s*([A-Za-z][A-Za-z0-9_-]{2,30})\s*\)", rec.content):
            _push(handle)
    for emp in emp_candidates:
        _push(emp)
    return tokens


def _expand_email_threads(email_records: list[EvidenceRecord], data_dir: Path, max_threads: int = 5) -> list[EvidenceRecord]:
    """Pull sibling messages sharing thread_id with top email hits (e.g. request EM-0013 alongside reply EM-0014)."""
    emails_file = data_dir / "emails" / "emails.json"
    if not emails_file.exists():
        return []
    ranked_emails = sorted(email_records, key=lambda r: -(float(r.relevance) if r.relevance is not None else 0.0))
    tid_scores: dict[str, float] = {}
    existing_ids = {str((r.metadata or {}).get("email_id") or r.source_identifier) for r in email_records}
    for r in ranked_emails:
        tid = str((r.metadata or {}).get("thread_id") or "")
        if tid and tid not in tid_scores:
            tid_scores[tid] = float(r.relevance) if r.relevance is not None else 0.25
        if len(tid_scores) >= max_threads:
            break
    if not tid_scores:
        return []

    try:
        all_emails = json.loads(emails_file.read_text(encoding="utf-8"))
    except Exception:
        return []

    att_dir = data_dir / "emails" / "attachments"
    att_cache: dict[str, str] = {}
    if att_dir.exists():
        for att in att_dir.iterdir():
            if att.is_file() and att.suffix.lower() in {".txt", ".md", ".csv", ".log"}:
                att_cache[att.name] = att.read_text(encoding="utf-8", errors="replace")

    per_thread_added: dict[str, int] = {}
    added: list[EvidenceRecord] = []
    for em in all_emails:
        em_id = str(em.get("email_id") or "")
        tid = str(em.get("thread_id") or "")
        if tid not in tid_scores or not em_id or em_id in existing_ids:
            continue
        if per_thread_added.get(tid, 0) >= 3:
            continue
        existing_ids.add(em_id)
        per_thread_added[tid] = per_thread_added.get(tid, 0) + 1
        att_names = em.get("attachments") or []
        att_txt = ""
        if att_names:
            att_txt = "\nAttachments:\n" + "\n".join(
                f"[{Path(n).name}]: {att_cache.get(Path(n).name, '')[:800]}"
                for n in att_names
                if Path(n).name in att_cache
            )
        content = (
            f"Subject: {em.get('subject')}\n"
            f"Thread: {tid} | From: {em.get('sender')} -> {em.get('recipients')}\n"
            f"UTC: {em.get('timestamp_utc')}\n"
            f"Body: {str(em.get('body') or '')[:1400]}{att_txt}"
        )
        added.append(
            EvidenceRecord(
                evidence_id=f"EMAIL-T-{len(added)+1}",
                source_type="email",
                source_file="emails.json",
                source_name="emails.json",
                source_reference=f"[EMAIL: {em_id}]",
                source_identifier=em_id,
                timestamp_utc=em.get("timestamp_utc"),
                content=content,
                relevance=max(0.05, round(tid_scores[tid] - 0.01, 4)),
                metadata={
                    "email_id": em_id,
                    "thread_id": tid,
                    "sender": em.get("sender"),
                    "recipients": em.get("recipients"),
                    "attachments": att_names,
                },
            )
        )
    return added


def _expand_slack_threads(slack_records: list[EvidenceRecord], data_dir: Path, max_threads: int = 6) -> list[EvidenceRecord]:
    """Pull sibling Slack replies sharing thread_ts with top Slack hits so brief follow-ups (SL-0159, SL-0198) survive."""
    slack_dir = data_dir / "slack"
    msgs_file = slack_dir / "messages.json"
    if not msgs_file.exists():
        return []
    ranked_slack = sorted(slack_records, key=lambda r: -(float(r.relevance) if r.relevance is not None else 0.0))
    key_scores: dict[tuple[str, str], float] = {}
    existing_ids = {str((r.metadata or {}).get("message_id") or r.source_identifier) for r in slack_records}
    for r in ranked_slack:
        meta = r.metadata or {}
        ch_id = str(meta.get("channel_id") or "")
        t_ts = str(meta.get("thread_ts") or "")
        if t_ts and (ch_id, t_ts) not in key_scores:
            key_scores[(ch_id, t_ts)] = float(r.relevance) if r.relevance is not None else 0.25
        if len(key_scores) >= max_threads:
            break
    if not key_scores:
        return []

    try:
        all_msgs = json.loads(msgs_file.read_text(encoding="utf-8"))
        ch_file = slack_dir / "channels.json"
        usr_file = slack_dir / "users.json"
        ch_map = {c.get("channel_id"): c.get("name") for c in json.loads(ch_file.read_text(encoding="utf-8"))} if ch_file.exists() else {}
        usr_map = {u.get("emp_id"): u for u in json.loads(usr_file.read_text(encoding="utf-8"))} if usr_file.exists() else {}
    except Exception:
        return []

    per_thread_added: dict[tuple[str, str], int] = {}
    added: list[EvidenceRecord] = []
    for msg in all_msgs:
        mid = str(msg.get("message_id") or "")
        ch_id = str(msg.get("channel_id") or "")
        t_ts = str(msg.get("thread_ts") or "")
        tkey = (ch_id, t_ts)
        if tkey not in key_scores or not mid or mid in existing_ids:
            continue
        if per_thread_added.get(tkey, 0) >= 3:
            continue
        existing_ids.add(mid)
        per_thread_added[tkey] = per_thread_added.get(tkey, 0) + 1
        raw_ch = str(ch_map.get(ch_id) or ch_id or "#unknown").strip()
        channel = f"#{raw_ch.lstrip('#')}"
        emp_id = str(msg.get("emp_id") or "")
        usr = usr_map.get(emp_id) or {}
        author = str(usr.get("name") or emp_id or "Unknown")
        role = str(usr.get("role") or "")
        reply_flag = " (thread reply)" if msg.get("is_thread_reply") else ""
        content = f"{channel} ({ch_id}) | {author} [{emp_id}, {role}]{reply_flag} @ {msg.get('timestamp_utc')}:\n{msg.get('text')}"
        added.append(
            EvidenceRecord(
                evidence_id=f"SLACK-T-{len(added)+1}",
                source_type="slack",
                source_file="messages.json",
                source_name="messages.json",
                source_reference=f"[SLACK: {mid}]",
                source_identifier=mid,
                timestamp_utc=msg.get("timestamp_utc"),
                content=content,
                relevance=max(0.05, round(key_scores[tkey] - 0.01, 4)),
                metadata={
                    "message_id": mid,
                    "channel_id": ch_id,
                    "channel": channel,
                    "thread_ts": t_ts,
                    "is_thread_reply": msg.get("is_thread_reply"),
                    "emp_id": emp_id,
                    "author": author,
                },
            )
        )
    return added


def _enrich_per_source_coverage(
    question: str,
    state: OrchestratorState,
    settings: Settings,
    vector_store=None,
) -> OrchestratorState:
    """Ensure every source contributes at least 3-5 relevant chunks (via raised top-k & thread expansion) before re-ranking."""
    records = list(state.get("evidence_records") or [])
    sql_res = state.get("sql_result")

    # 1. Documents first: raise top_k (12 vs default 5) so financial summaries + all policy pages survive alongside top matches.
    initial_leads = _collect_focused_leads(records, sql_res)
    if vector_store is not None or any(r.source_type == "document" for r in records):
        try:
            raised_k = max(12, settings.retrieval_top_k + 7)
            doc_queries = (question, " ".join([*initial_leads, question]).strip()) if initial_leads else (question,)
            for dq in doc_queries:
                doc_out = search_documents(dq, settings, vector_store=vector_store, top_k=raised_k)
                if doc_out.status == "ok" and doc_out.chunks:
                    records.extend(build_evidence_records(doc_out, None))
        except Exception:
            pass

    # Re-collect focused leads after raised-k document enrichment (captures entity IDs like CR-208 in financial docs).
    leads = _collect_focused_leads(records, sql_res)
    lead_q = " ".join(leads[:5]).strip()

    # 2. Emails: query directly + focused entity leads (without diluting question) + expand thread_id siblings.
    try:
        extra_emails = list(search_emails_tool(question, settings, limit=18))
        if lead_q:
            extra_emails.extend(search_emails_tool(lead_q, settings, limit=10))
        email_pool = [r for r in records if r.source_type == "email"] + extra_emails
        email_siblings = _expand_email_threads(email_pool, settings.data_dir, max_threads=5)
        records.extend(extra_emails)
        records.extend(email_siblings)
    except Exception:
        pass

    # 3. Slack: query directly + focused entity leads + expand thread_ts siblings (captures SL-0159, SL-0197, SL-0198).
    try:
        extra_slack = list(search_slack_tool(question, settings, limit=18))
        if lead_q:
            extra_slack.extend(search_slack_tool(lead_q, settings, limit=12))
        slack_pool = [r for r in records if r.source_type == "slack"] + extra_slack
        slack_siblings = _expand_slack_threads(slack_pool, settings.data_dir, max_threads=6)
        records.extend(extra_slack)
        records.extend(slack_siblings)
    except Exception:
        pass

    # 4. Logs: ensure log coverage if initial pass had fewer than 5 log entries and logs are relevant.
    if sum(1 for r in records if r.source_type == "log") < 5:
        try:
            extra_logs = search_logs_tool(lead_q or question, settings, limit=12)
            records.extend(extra_logs)
        except Exception:
            pass

    # Merge, deduplicate (keeping highest-relevance score for each source item), and re-rank per source type.
    best_by_key: dict[tuple[str, str], EvidenceRecord] = {}
    for rec in records:
        dk = (rec.source_type, rec.source_identifier or rec.source_reference or rec.content[:120])
        prev = best_by_key.get(dk)
        if prev is None:
            best_by_key[dk] = rec
            continue
        cur_rel = float(rec.relevance) if rec.relevance is not None else (9.9 if rec.source_type == "document" else 0.0)
        prev_rel = float(prev.relevance) if prev.relevance is not None else (9.9 if prev.source_type == "document" else 0.0)
        better = (cur_rel < prev_rel) if rec.source_type == "document" else (cur_rel > prev_rel)
        if better:
            best_by_key[dk] = rec
    deduped = list(best_by_key.values())

    per_source_cap = {"document": 10, "sql": 5, "email": 10, "slack": 14, "log": 8}
    merged: list[EvidenceRecord] = []
    for stype in ("document", "sql", "email", "slack", "log"):
        typed = [r for r in deduped if r.source_type == stype]
        if stype == "document":
            # Lower distance is better for pgvector cosine distance scores.
            typed.sort(key=lambda r: float(r.relevance) if r.relevance is not None else 9.9)
        elif stype in ("email", "slack", "log"):
            typed.sort(key=lambda r: -(float(r.relevance) if r.relevance is not None else 0.0))
        merged.extend(typed[: per_source_cap[stype]])

    return {**state, "evidence_records": merged}


def format_retrieval_debug_report(
    question: str,
    records: list[EvidenceRecord],
    prompt_len: int,
) -> str:
    """Format debug lines listing each chunk's source type, ID, score, first 120 chars, and prompt length."""
    lines = [f"[RETRIEVAL_DEBUG] question={question!r} total_chunks={len(records)} final_prompt_len={prompt_len}"]
    for rec in records:
        score = rec.relevance if rec.relevance is not None else (rec.metadata or {}).get("score")
        preview = " ".join(str(rec.content or "").split())[:120]
        lines.append(f"  - type={rec.source_type} id={rec.source_identifier or rec.evidence_id} score={score} text={preview!r}")
    return "\n".join(lines)


def _cache_digest(*parts: Any) -> str:
    joined = "\x1f".join(str(p) for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def invalidate_query_cache() -> None:
    """Bump cache epoch and drop cached retrieval/answer entries (e.g., after document re-indexing)."""
    global _CACHE_EPOCH
    with _CACHE_LOCK:
        _CACHE_EPOCH += 1
        _RETRIEVAL_CACHE.clear()
        _ANSWER_CACHE.clear()


def clear_query_cache() -> None:
    """Clear retrieval & answer caches and reset hit/miss counters."""
    global _CACHE_EPOCH
    with _CACHE_LOCK:
        _CACHE_EPOCH += 1
        _RETRIEVAL_CACHE.clear()
        _ANSWER_CACHE.clear()
        for k in _CACHE_STATS:
            _CACHE_STATS[k] = 0


def get_query_cache_stats() -> dict[str, int]:
    """Return current cache sizes and hit/miss counters."""
    with _CACHE_LOCK:
        return {
            **_CACHE_STATS,
            "retrieval_entries": len(_RETRIEVAL_CACHE),
            "answer_entries": len(_ANSWER_CACHE),
        }


def retrieve_evidence_for_question(
    question: str,
    settings: Settings,
    history: list[dict[str, Any]] | None = None,
    vector_store=None,
    use_cache: bool = True,
) -> OrchestratorState:
    """Run existing 5-source LangGraph retrieval plus balanced per-source enrichment (with TTL cache)."""
    cache_enabled = _is_query_cache_enabled(use_cache)
    hist_list = history or []
    cache_key = _cache_digest(
        "ret",
        " ".join(question.strip().lower().split()),
        format_conversation_history(hist_list),
        settings.retrieval_top_k,
        str(settings.documents_dir),
        str(settings.data_dir),
        _CACHE_EPOCH,
    )
    now = time.monotonic()
    if cache_enabled:
        with _CACHE_LOCK:
            hit = _RETRIEVAL_CACHE.get(cache_key)
            if hit is not None and (now - hit[0]) <= _QUERY_CACHE_TTL_S:
                _RETRIEVAL_CACHE.move_to_end(cache_key)
                _CACHE_STATS["retrieval_hits"] += 1
                return copy.deepcopy(hit[1])
            _RETRIEVAL_CACHE.pop(cache_key, None)
            _CACHE_STATS["retrieval_misses"] += 1

    retrieval_q = build_retrieval_question(question, hist_list)
    state = run_orchestrator(
        retrieval_q,
        settings,
        vector_store=vector_store,
        synthesis_llm=_RetrievalOnlySynthesisLLM(),
    )
    enriched = _enrich_per_source_coverage(question, state, settings, vector_store=vector_store)
    has_err = bool(enriched.get("errors")) or any(
        v == "error" for v in (enriched.get("tool_status") or {}).values()
    )
    if cache_enabled and not has_err:
        with _CACHE_LOCK:
            _RETRIEVAL_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(enriched))
            _RETRIEVAL_CACHE.move_to_end(cache_key)
            while len(_RETRIEVAL_CACHE) > _QUERY_CACHE_MAX:
                _RETRIEVAL_CACHE.popitem(last=False)
    return enriched


def stream_formatted_answer(
    question: str,
    state: OrchestratorState,
    settings: Settings,
    history: list[dict[str, Any]] | None = None,
    enable_rate_limit_sleep: bool = True,
    temperature: float = 0.1,
    debug_retrieval: bool = False,
    use_cache: bool = True,
    model_factory=build_chat_model,
) -> Iterator[str]:
    """Stream the final answer after retrieval using build_answer_prompt and temperature 0.0-0.2."""
    records = state.get("evidence_records", [])
    evidence_str = format_evidence_chunks(
        records,
        sql_result=state.get("sql_result"),
    )
    history_str = format_conversation_history(history or [])
    prompt = build_answer_prompt(question=question, evidence=evidence_str, history=history_str)
    if debug_retrieval or os.getenv("DEBUG_RETRIEVAL", "").strip() == "1":
        _RETRIEVAL_LOGGER.warning("%s", format_retrieval_debug_report(question, records, len(prompt)))

    cache_enabled = _is_query_cache_enabled(use_cache)
    ans_key = _cache_digest(
        "ans",
        prompt,
        settings.chat_model,
        round(float(temperature), 3),
        getattr(model_factory, "__name__", ""),
        id(model_factory),
        _CACHE_EPOCH,
    )
    now = time.monotonic()
    if cache_enabled:
        with _CACHE_LOCK:
            hit = _ANSWER_CACHE.get(ans_key)
            if hit is not None and (now - hit[0]) <= _QUERY_CACHE_TTL_S:
                _ANSWER_CACHE.move_to_end(ans_key)
                _CACHE_STATS["answer_hits"] += 1
                yield hit[1]
                return
            _ANSWER_CACHE.pop(ans_key, None)
            _CACHE_STATS["answer_misses"] += 1

    messages = [("human", prompt)]

    candidate_models = (settings.chat_model, *settings.chat_fallback_models)
    last_exc: Exception | None = None
    for idx, model_name in enumerate(candidate_models):
        emitted_any = False
        collected: list[str] = []
        try:
            llm = model_factory(settings, model_name=model_name, temperature=temperature)
            if hasattr(llm, "stream"):
                for chunk in llm.stream(messages):
                    delta = _raw_chunk_text(getattr(chunk, "content", chunk))
                    if delta:
                        emitted_any = True
                        collected.append(delta)
                        yield delta
                full_text = "".join(collected).strip()
                if cache_enabled and full_text:
                    with _CACHE_LOCK:
                        _ANSWER_CACHE[ans_key] = (time.monotonic(), full_text)
                        _ANSWER_CACHE.move_to_end(ans_key)
                        while len(_ANSWER_CACHE) > _QUERY_CACHE_MAX:
                            _ANSWER_CACHE.popitem(last=False)
                return
            resp = llm.invoke(messages)
            text = message_text(getattr(resp, "content", resp))
            if text:
                if cache_enabled:
                    with _CACHE_LOCK:
                        _ANSWER_CACHE[ans_key] = (time.monotonic(), text)
                        _ANSWER_CACHE.move_to_end(ans_key)
                        while len(_ANSWER_CACHE) > _QUERY_CACHE_MAX:
                            _ANSWER_CACHE.popitem(last=False)
                yield text
            return
        except Exception as exc:
            last_exc = exc
            if emitted_any:
                raise
            if is_transient_capacity_error(exc):
                if enable_rate_limit_sleep and "429" in str(exc).lower() and idx < len(candidate_models) - 1:
                    time.sleep(1.5)
                continue
            raise

    raise RuntimeError(str(last_exc) if last_exc else "All configured chat models are unavailable.")


def ask_intelligence_assistant(
    question: str,
    settings: Settings,
    history: list[dict[str, Any]] | None = None,
    vector_store=None,
    enable_rate_limit_sleep: bool = True,
    temperature: float = 0.1,
    model_factory=build_chat_model,
) -> dict[str, Any]:
    """Non-streaming helper combining retrieval and strict-prompt answer generation."""
    state = retrieve_evidence_for_question(
        question=question,
        settings=settings,
        history=history,
        vector_store=vector_store,
    )
    answer_text = "".join(
        stream_formatted_answer(
            question=question,
            state=state,
            settings=settings,
            history=history,
            enable_rate_limit_sleep=enable_rate_limit_sleep,
            temperature=temperature,
            model_factory=model_factory,
        )
    ).strip()
    sources = build_structured_sources(state.get("evidence_records", []), sql_result=state.get("sql_result"))
    limitations = _collect_limitations(state, answer_text)
    return {
        "answer": answer_text,
        "sources": sources,
        "limitations": limitations,
        "state": state,
    }


def _escape_plain_segment(segment: str) -> str:
    """Wrap email addresses and Slack channel tags in inline code so Streamlit does not auto-link or double-hash."""
    out = _EMAIL_ADDR_RE.sub(lambda m: f"`{m.group(1)}`", segment)

    def _replace_channel(m: re.Match[str]) -> str:
        prefix, channel = m.group(1), m.group(2)
        if re.fullmatch(r"p\d+", channel, re.IGNORECASE):
            return m.group(0)
        return f"{prefix}`#{channel}`"

    return _SLACK_CH_RE.sub(_replace_channel, out)


def format_answer_markdown(raw_text: str) -> str:
    """Convert '•' and '*' bullets into real Markdown list items and protect emails and Slack #channels."""
    if not raw_text:
        return ""

    out_lines: list[str] = []
    in_list = False
    for line in raw_text.splitlines():
        stripped = line.strip()
        if _ANSWER_HEADER_RE.match(stripped) and not _ANSWER_HEADER_RE.match(stripped).group(1).strip():
            in_list = False
            out_lines.append("Answer:")
            continue
        if _EVIDENCE_HEADER_RE.match(stripped) and not _EVIDENCE_HEADER_RE.match(stripped).group(1).strip():
            in_list = False
            out_lines.append("Supporting Evidence:")
            continue

        # Protect text outside inline code spans from auto-linking emails or doubling #channel hashes.
        parts = _INLINE_CODE_SPLIT_RE.split(line)
        safe_line = "".join(
            p if (p.startswith("`") and p.endswith("`")) else _escape_plain_segment(p)
            for p in parts
        )

        bullet_match = re.match(r"^\s*(?:•|\*(?!\*))\s*(.*)$", safe_line)
        if bullet_match:
            if not in_list and out_lines and out_lines[-1].strip() != "":
                out_lines.append("")
            in_list = True
            out_lines.append(f"- {bullet_match.group(1).strip()}")
        else:
            if stripped == "":
                in_list = False
            elif re.match(r"^\s*-\s+", safe_line):
                if not in_list and out_lines and out_lines[-1].strip() != "":
                    out_lines.append("")
                in_list = True
            else:
                in_list = False
            out_lines.append(safe_line)

    return "\n".join(out_lines).strip()


def split_answer_and_evidence(raw_text: str) -> tuple[str, str, int]:
    """Parse raw answer into (answer_body, evidence_body, evidence_bullet_count) preserving every bullet."""
    if not raw_text:
        return "", "", 0

    lines = raw_text.splitlines()
    ans_lines: list[str] = []
    ev_lines: list[str] = []
    mode = "answer"
    for line in lines:
        ans_m = _ANSWER_HEADER_RE.match(line)
        if ans_m:
            mode = "answer"
            if ans_m.group(1).strip():
                ans_lines.append(ans_m.group(1).strip())
            continue
        ev_m = _EVIDENCE_HEADER_RE.match(line)
        if ev_m:
            mode = "evidence"
            if ev_m.group(1).strip():
                ev_lines.append(ev_m.group(1).strip())
            continue
        if mode == "evidence":
            ev_lines.append(line)
        else:
            ans_lines.append(line)

    answer_body = "\n".join(ans_lines).strip()
    evidence_body = "\n".join(ev_lines).strip()
    ev_count = sum(
        1 for ln in ev_lines if re.match(r"^\s*(?:•|-|\*(?!\*))\s+\S+", ln)
    )
    if evidence_body and ev_count == 0:
        ev_count = sum(1 for ln in ev_lines if ln.strip())
    return answer_body, evidence_body, ev_count


def generate_followup_suggestions(
    question: str,
    answer: str,
    settings: Settings,
    temperature: float = 0.3,
    model_factory=build_chat_model,
) -> list[str]:
    """Generate 2-3 short follow-up questions grounded strictly in the assistant answer (silent [] on failure)."""
    if not (question or "").strip() or not (answer or "").strip():
        return []

    messages = [
        (
            "system",
            "Generate a JSON array of 3 concise follow-up questions (each under 14 words) "
            "grounded strictly in the entities, policies, and findings mentioned in the provided answer. "
            "Respond with ONLY a valid JSON array of strings.",
        ),
        (
            "human",
            f"Original question:\n{question.strip()}\n\nAnswer:\n{answer.strip()[:2000]}\n\nJSON array:",
        ),
    ]
    for model_name in (settings.chat_model, *settings.chat_fallback_models):
        try:
            llm = model_factory(settings, model_name=model_name, temperature=temperature)
            resp = llm.invoke(messages)
            raw = message_text(getattr(resp, "content", resp)).strip()
            if raw.startswith("```"):
                lines = [ln for ln in raw.splitlines() if not ln.strip().startswith("```")]
                raw = "\n".join(lines).strip()
            match = _JSON_LIST_RE.search(raw)
            if match:
                raw = match.group(0)
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                cleaned: list[str] = []
                for item in parsed:
                    if isinstance(item, dict):
                        val = item.get("question") or item.get("text") or next(iter(item.values()), "")
                    else:
                        val = item
                    txt = str(val or "").strip()
                    if txt:
                        cleaned.append(txt)
                if cleaned:
                    return cleaned[:3]
        except Exception as exc:
            if is_transient_capacity_error(exc) or isinstance(exc, json.JSONDecodeError):
                continue
            return []
    return []


def log_answer_feedback(
    question: str,
    answer: str,
    rating: str,
    feedback_path: Path | None = None,
    redact: bool = True,
) -> Path:
    """Append thumbs-up/down rating JSON line to feedback.jsonl (redacting PII by default)."""
    target = feedback_path or (PROJECT_ROOT / "feedback.jsonl")
    clean_q = redact_pii(question) if redact else question
    clean_a = redact_pii(answer) if redact else answer
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question": clean_q,
        "answer": clean_a,
        "rating": rating,
        "pii_redacted": bool(redact),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return target


def export_chat_markdown(
    messages: list[dict[str, Any]],
    mask_pii: bool = False,
    mask_financials: bool = False,
) -> str:
    """Render a conversation transcript into clean Markdown with optional PII masking."""
    lines = ["# MWI Intelligence Investigation Transcript", ""]
    for msg in messages:
        role = "User" if msg.get("role") == "user" else "Assistant"
        body = str(msg.get("content") or "").strip()
        if mask_pii:
            body = redact_pii(body, mask_financials=mask_financials)
        lines.append(f"## {role}")
        lines.append(body)
        lines.append("")
    return "\n".join(lines).strip() + "\n"

