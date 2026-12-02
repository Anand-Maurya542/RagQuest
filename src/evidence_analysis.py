from __future__ import annotations

import re

from src.orchestrator_schemas import (
    DocumentSearchOutput,
    EvidenceAnalysis,
    EvidenceRecord,
    SqlQueryOutput,
)

_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(₹|\$|INR|USD)\s*)?(\d[\d,]*(?:\.\d+)?)\s*(%)?(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)
_METRIC_CONTEXT_WORDS = (
    "total",
    "totaled",
    "revenue",
    "payout",
    "sales",
    "net",
    "gross",
    "amount",
    "churn",
    "conversion",
    "hours",
    "minutes",
    "commission",
    "disbursed",
)
_NON_METRIC_CODE_WORDS = (
    "section",
    "iso",
    "pg_err",
    "err_",
    "inc-",
    "prj-",
    "ovr-",
    "em-",
    "sl-",
    "pay-",
    "txn-",
    "v3.",
    "port ",
    "tds",
    "gst",
)
_QUARTER_RE = re.compile(r"\b(q[1-4])\b", re.IGNORECASE)
_MONTH_MAP = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
}


def _extract_document_numbers(text: str) -> list[dict]:
    found: list[dict] = []
    for match in _NUMBER_RE.finditer(text):
        currency = (match.group(1) or "").upper()
        raw_num = match.group(2).replace(",", "")
        is_pct = bool(match.group(3))
        try:
            val = float(raw_num)
        except ValueError:
            continue

        # Never treat years (1900..2100) as financial metrics unless explicitly currency/percent-tagged
        has_currency = bool(currency)
        if 1900 <= val <= 2100 and val.is_integer() and not has_currency and not is_pct:
            continue

        before_ch = text[match.start() - 1 : match.start()]
        after_ch = text[match.end() : match.end() + 1]
        # Skip CIDR masks (/24), split ratios (70/30), and numbered section bullets (2., 3., 4.)
        if not has_currency and not is_pct:
            if before_ch == "/" or after_ch == "/":
                continue
            if after_ch == "." and val < 100:
                continue

        left_win = text[max(0, match.start() - 48) : match.start()].lower()
        right_win = text[match.end() : min(len(text), match.end() + 48)].lower()
        window = left_win + " " + right_win

        # Skip error codes, section numbers (194J/194O), HTTP versions, ISO codes, IDs
        if any(code in window for code in _NON_METRIC_CODE_WORDS):
            if not has_currency and not is_pct:
                continue

        # Accept explicit currency / percent OR large unitless totals explicitly phrased as metric totals
        explicit_phrase = bool(re.search(r"\b(?:total(?:ed)?|reported\s+as|was|equals?)\s*$", left_win.strip()))
        has_metric_ctx = any(w in window for w in _METRIC_CONTEXT_WORDS)
        if not (has_currency or is_pct or (has_metric_ctx and explicit_phrase and val >= 100)):
            continue

        # Extract optional quarter / month period tag in the document header or local match window
        period_scope_text = f"{text[:600]} {text[max(0, match.start() - 120) : min(len(text), match.end() + 120)]}".lower()
        doc_periods = {q.lower() for q in _QUARTER_RE.findall(period_scope_text)}
        local_months: set[str] = set()
        for mname, mnum in _MONTH_MAP.items():
            if mname in period_scope_text:
                doc_periods.add(f"-{mnum}")
                if mnum in ("01", "02", "03"):
                    doc_periods.add("q1")
                elif mnum in ("04", "05", "06"):
                    doc_periods.add("q2")
                elif mnum in ("07", "08", "09"):
                    doc_periods.add("q3")
                else:
                    doc_periods.add("q4")
            if mname in window:
                local_months.add(f"-{mnum}")

        if any(w in window for w in ("transaction", "txn", "super-crown", "gems")):
            doc_metric_kind = "transactions"
        elif any(w in f"{text[:250].lower()} {window}" for w in ("disbursement", "disbursed", "payout", "creator earnings", "platform fee")):
            doc_metric_kind = "payouts"
        else:
            doc_metric_kind = "generic"

        if "gross" in window:
            doc_basis = "gross"
        elif "net" in window or "disbursed" in window:
            doc_basis = "net"
        elif "platform fee" in window or "retained" in window or "commission" in window:
            doc_basis = "fee"
        else:
            doc_basis = "unspecified"

        if any(w in period_scope_text for w in ("settled (paid)", "paid)", "cleared payout")):
            doc_status_filter = "PAID_ONLY"
        elif "frozen" in window:
            doc_status_filter = "FROZEN_ONLY"
        else:
            doc_status_filter = "UNSPECIFIED"

        cohort_subset = bool(local_months or re.search(r"\b(ag-\d{2}|cr-\d{3}|cohort|july 2026|august 2026|september 2026|monthly)\b", window))

        unit = "pct" if is_pct else ("USD" if currency == "$" or currency == "USD" else ("INR" if currency in ("₹", "INR") else "numeric"))
        found.append(
            {
                "value": val,
                "is_pct": is_pct,
                "unit": unit,
                "raw": match.group(0).strip(),
                "context": window.strip(),
                "periods": sorted(doc_periods),
                "local_months": sorted(local_months),
                "metric_kind": doc_metric_kind,
                "basis": doc_basis,
                "status_filter": doc_status_filter,
                "cohort_subset": cohort_subset,
            }
        )
    return found


def _infer_sql_periods(sql_result: SqlQueryOutput) -> set[str]:
    periods: set[str] = set()
    q_low = (sql_result.question or "").lower() + " " + (sql_result.sql or "").lower()
    for q in _QUARTER_RE.findall(q_low):
        periods.add(q.lower())
    for m in re.finditer(r"20\d{2}-(\d{2})", q_low):
        mo = m.group(1)
        periods.add(f"-{mo}")
        periods.add("q1" if mo in ("01", "02", "03") else "q2" if mo in ("04", "05", "06") else "q3" if mo in ("07", "08", "09") else "q4")
    for row in sql_result.rows[:25]:
        for k, v in row.items():
            if any(h in k.lower() for h in ("date", "month", "created", "paid", "period")) and v is not None:
                s = str(v)
                m = re.search(r"20\d{2}-(\d{2})", s)
                if m:
                    mo = m.group(1)
                    periods.add(f"-{mo}")
                    if mo in ("01", "02", "03"):
                        periods.add("q1")
                    elif mo in ("04", "05", "06"):
                        periods.add("q2")
                    elif mo in ("07", "08", "09"):
                        periods.add("q3")
                    else:
                        periods.add("q4")
    return periods


_POLICY_THRESHOLD_WORDS = (
    "minimum",
    "threshold",
    "cap",
    "limit",
    "exceeding",
    "above",
    "below",
    "pack",
    "bundle",
    "price",
    "cost",
    "each",
    "per ",
    "/mo",
    "/month",
    "/yr",
    "tier 1",
    "tier 2",
    "tier 3",
    "subscribe",
    "subscription",
    "example",
    "sample",
    "override",
    "referral",
    "chargeback",
    "gst",
    "tds",
    "penalty",
)
_AGGREGATE_DOC_WORDS = ("total", "totaled", "reported as", "sum ", "disbursed", "gross ", "net ", "revenue")


def _infer_sql_scope(sql_result: SqlQueryOutput, col: str) -> dict[str, Any]:
    """Infer metric definition, revenue stream, entity scope, gross/net basis, and status filter."""
    sql_low = (sql_result.sql or "").lower()
    tables_low = " ".join(sql_result.table_names).lower()
    c_low = col.lower()

    if "transactions" in tables_low or "from transactions" in sql_low or "txn" in c_low:
        metric_kind = "transactions"
    elif "payouts" in tables_low or "from payouts" in sql_low or "payout" in c_low:
        metric_kind = "payouts"
    else:
        metric_kind = "generic"

    if "fee" in c_low or "commission" in c_low:
        basis = "fee"
    elif "net" in c_low:
        basis = "net"
    elif "gross" in c_low or "amount" in c_low:
        basis = "gross"
    else:
        basis = "unspecified"

    if re.search(r"status\s*=\s*['\"]paid['\"]", sql_low):
        status_filter = "PAID_ONLY"
    elif re.search(r"status\s*=\s*['\"]completed['\"]", sql_low):
        status_filter = "COMPLETED_ONLY"
    elif "group by" in sql_low or "status" in sql_low:
        status_filter = "MULTI_STATUS"
    else:
        status_filter = "ALL_STATUSES"

    has_subset_filter = bool(re.search(r"\bwhere\b.*(?:agency_id|creator_id|month|2026-\d{2})", sql_low))
    has_entity_cols = any(k in [c.lower() for c in sql_result.columns] for k in ("creator_id", "agency_id", "payout_id"))

    if "super_crown" in sql_low:
        rev_stream = "super_crown"
    elif "mwi_gems" in sql_low:
        rev_stream = "mwi_gems"
    elif "subscription" in sql_low:
        rev_stream = "subscription"
    else:
        rev_stream = "mixed_or_unspecified"

    return {
        "metric_kind": metric_kind,
        "basis": basis,
        "status_filter": status_filter,
        "has_subset_filter": has_subset_filter,
        "has_entity_cols": has_entity_cols,
        "rev_stream": rev_stream,
    }


def _are_metrics_compatible(
    col: str,
    sql_result: SqlQueryOutput,
    dnum: dict,
    sql_periods: set[str],
) -> tuple[bool, str]:
    """Verify metric definition, currency, period, cohort, gross/net basis, and status compatibility."""
    c_low = col.lower()
    col_is_pct = "pct" in c_low or "percent" in c_low or "rate" in c_low
    if col_is_pct != dnum["is_pct"]:
        return False, "NON_COMPARABLE_SCOPE: unit mismatch (percent vs scalar)"

    doc_unit = dnum.get("unit", "numeric")
    if "usd" in c_low and doc_unit == "INR":
        return False, "NON_COMPARABLE_SCOPE: currency mismatch (SQL USD vs doc INR)"
    if "inr" in c_low and doc_unit == "USD":
        return False, "NON_COMPARABLE_SCOPE: currency mismatch (SQL INR vs doc USD)"

    # Avoid comparing non-comparable SQL counts/rates/ratios against monetary totals
    if not col_is_pct and any(x in c_low for x in ("count", "_id", "pct", "hours", "minutes")) and doc_unit in ("INR", "USD"):
        return False, "NON_COMPARABLE_SCOPE: metric type mismatch (non-monetary SQL metric vs currency)"

    sql_scope = _infer_sql_scope(sql_result, col)
    doc_kind = dnum.get("metric_kind", "generic")
    if sql_scope["metric_kind"] != "generic" and doc_kind != "generic" and sql_scope["metric_kind"] != doc_kind:
        return False, (
            f"NON_COMPARABLE_SCOPE: metric definition mismatch "
            f"(SQL {sql_scope['metric_kind']} vs doc {doc_kind})"
        )

    # Period compatibility: disjoint quarters/months OR multi-quarter SQL vs single-quarter doc report
    doc_periods = set(dnum.get("periods") or [])
    if doc_periods and sql_periods and not (doc_periods & sql_periods):
        return False, f"NON_COMPARABLE_SCOPE: period mismatch (doc={sorted(doc_periods)} vs SQL={sorted(sql_periods)})"
    doc_quarters = {p for p in doc_periods if p.startswith("q")}
    sql_quarters = {p for p in sql_periods if p.startswith("q")}
    if doc_quarters and sql_quarters and doc_quarters != sql_quarters:
        return False, f"NON_COMPARABLE_SCOPE: period span mismatch (doc={sorted(doc_quarters)} vs SQL={sorted(sql_quarters)})"
    if "q3" in doc_periods and sql_scope["metric_kind"] == "transactions" and "q3" not in sql_periods:
        return False, "NON_COMPARABLE_SCOPE: period/entity mismatch (Q3 summary doc vs Q4/transactions ledger)"
    if "q3" in doc_periods and "group by" in (sql_result.sql or "").lower() and "q3" not in (sql_result.sql or "").lower() and not sql_periods:
        return False, "NON_COMPARABLE_SCOPE: period scope mismatch (Q3 doc report vs unfiltered multi-period SQL aggregate)"

    # Unaggregated multi-table JOIN guard: cannot sum row-level joined columns as platform-wide aggregates
    sql_low = (sql_result.sql or "").lower()
    if "join " in sql_low and "sum(" not in sql_low and sql_scope["has_entity_cols"]:
        return False, "NON_COMPARABLE_SCOPE: row-level JOIN query cannot be summed against platform-wide document totals"

    # Reject unit pricing, subscription tiers (/mo), policy thresholds, caps, and non-aggregate numbers
    ctx = dnum.get("context", "")
    if not col_is_pct and any(w in ctx for w in ("/mo", "/month", "/yr", "tier 1", "tier 2", "tier 3", "subscribe")):
        return False, "NON_COMPARABLE_SCOPE: unit subscription/pricing tier figure vs aggregate SQL metric"
    if not col_is_pct and any(w in ctx for w in _POLICY_THRESHOLD_WORDS) and "total" not in ctx:
        return False, "NON_COMPARABLE_SCOPE: unit-price/threshold rule figure vs aggregate SQL metric"

    # Revenue-stream compatibility check (e.g., doc subscription/Super-Crown stream vs mixed SQL transactions/payouts)
    doc_stream = (
        "super_crown" if ("super-crown" in ctx or "super_crown" in ctx)
        else "subscription" if ("subscription" in ctx or "subscrib" in ctx)
        else "mwi_gems" if ("mwi_gems" in ctx or "gems" in ctx)
        else "unspecified"
    )
    if doc_stream != "unspecified" and sql_scope["rev_stream"] != "mixed_or_unspecified" and doc_stream != sql_scope["rev_stream"]:
        return False, f"NON_COMPARABLE_SCOPE: revenue stream mismatch (SQL {sql_scope['rev_stream']} vs doc {doc_stream})"
    if doc_stream != "unspecified" and sql_scope["rev_stream"] == "mixed_or_unspecified" and sql_scope["metric_kind"] == "payouts" and "payout" not in ctx:
        return False, f"NON_COMPARABLE_SCOPE: single-stream doc figure ({doc_stream}) vs un-partitioned payouts SQL metric"

    # Entity-scope guard (e.g., creator-level SQL rows CR-101 vs unrelated document narrative figures)
    if sql_scope["has_entity_cols"] and not any(tok in ctx for tok in ("payout", "total")) and sql_scope["metric_kind"] == "transactions":
        return False, "NON_COMPARABLE_SCOPE: creator/entity transaction rows vs non-matching document narrative"

    # Cohort / subset vs full-platform aggregate guard
    if dnum.get("cohort_subset") and not sql_scope["has_subset_filter"] and "payout" not in ctx:
        return False, "NON_COMPARABLE_SCOPE: cohort/monthly subset in doc vs platform-wide SQL aggregate"
    if dnum.get("local_months") and not (set(dnum["local_months"]) & sql_periods):
        return False, f"NON_COMPARABLE_SCOPE: monthly slice {dnum['local_months']} in doc vs multi-month SQL aggregate"

    # Status filter mismatch (e.g., settled PAID-only report vs unfiltered status / GROUP BY status SQL)
    if dnum.get("status_filter") == "PAID_ONLY" and sql_scope["status_filter"] in ("MULTI_STATUS", "ALL_STATUSES"):
        return False, "NON_COMPARABLE_SCOPE: status filter mismatch (doc settled/PAID only vs unfiltered SQL statuses)"

    if "total" in c_low or "amount" in c_low or "revenue" in c_low or "payout" in c_low or "net" in c_low or "gross" in c_low or "fee" in c_low:
        doc_basis = dnum.get("basis", "unspecified")
        sql_basis = sql_scope["basis"]
        if doc_basis != "unspecified" and sql_basis != "unspecified" and doc_basis != sql_basis:
            # Allow generic payout totals if SQL column is explicitly net_inr and doc says "payout totaled" (doc_basis == "net")
            return False, f"NON_COMPARABLE_SCOPE: gross/net/fee basis mismatch (SQL {sql_basis} vs doc {doc_basis})"
        if not col_is_pct and not any(w in ctx for w in _AGGREGATE_DOC_WORDS):
            return False, "NON_COMPARABLE_SCOPE: document figure lacks aggregate metric context"
        return True, ""

    return False, f"NON_COMPARABLE_SCOPE: unmapped SQL column '{col}'"


def _summarize_sql_numeric_columns(sql_result: SqlQueryOutput) -> dict[str, dict[str, float]]:
    if not sql_result.rows:
        return {}
    col_values: dict[str, list[float]] = {}
    for row in sql_result.rows:
        for col, val in row.items():
            if isinstance(val, bool) or val is None:
                continue
            if isinstance(val, (int, float)):
                col_values.setdefault(col, []).append(float(val))
    summaries: dict[str, dict[str, float]] = {}
    for col, vals in col_values.items():
        if not vals:
            continue
        summaries[col] = {
            "count": float(len(vals)),
            "sum": round(sum(vals), 4),
            "min": round(min(vals), 4),
            "max": round(max(vals), 4),
            "avg": round(sum(vals) / len(vals), 4),
        }
    return summaries


def build_evidence_records(
    document_result: DocumentSearchOutput | None,
    sql_result: SqlQueryOutput | None,
    sql_citations: list[str] | None = None,
) -> list[EvidenceRecord]:
    """Normalize document chunks and SQL results into unified EvidenceRecord items with organizer citations."""
    records: list[EvidenceRecord] = []

    if document_result and document_result.chunks:
        for idx, chunk in enumerate(document_result.chunks, start=1):
            if chunk.page is not None:
                ident = f"{chunk.source}#p{chunk.page}"
            elif chunk.metadata.get("section"):
                ident = f"{chunk.source}#{chunk.metadata['section']}"
            else:
                ident = chunk.source
            ref = f"[DOC: {ident}]"
            records.append(
                EvidenceRecord(
                    evidence_id=f"DOC-{idx}",
                    source_type="document",
                    source_file=chunk.source,
                    source_name=chunk.source,
                    source_reference=ref,
                    source_identifier=ident,
                    timestamp_utc=None,
                    content=chunk.text,
                    relevance=chunk.score,
                    metadata={
                        "file_type": chunk.file_type,
                        "page": chunk.page,
                        "section": chunk.metadata.get("section"),
                        "chunk_id": chunk.chunk_id,
                        "chunk_index": chunk.chunk_index,
                        "score": chunk.score,
                    },
                )
            )

    if sql_result and sql_result.sql and sql_result.status in ("ok", "no_rows"):
        table_ref = ", ".join(sql_result.table_names) if sql_result.table_names else "business_database"
        first_table = sql_result.table_names[0].split(".")[-1] if sql_result.table_names else "database"
        effective_cites = sql_citations if sql_citations is not None else getattr(sql_result, "row_citations", [])
        if effective_cites:
            ref = ", ".join(effective_cites[:6])
            ident = effective_cites[0].strip("[]").replace("SQL: ", "")
        else:
            ident = f"{first_table}:query"
            ref = f"[SQL: {ident}]"

        # Preserve earliest/latest UTC timestamp found in returned SQL rows if present.
        ts_utc = None
        for row in sql_result.rows:
            for k, v in row.items():
                if isinstance(v, str) and v.endswith("Z") and "T" in v:
                    ts_utc = v
                    break
            if ts_utc:
                break

        preview_rows = sql_result.rows[:25]
        content = (
            f"Executed SQL: {sql_result.sql}\n"
            f"Row count: {sql_result.row_count}"
            + (" (truncated)" if sql_result.truncated else "")
            + f"\nRows: {preview_rows}"
        )
        records.append(
            EvidenceRecord(
                evidence_id="SQL-1",
                source_type="sql",
                source_file="mwi_enterprise.db",
                source_name=table_ref,
                source_reference=ref,
                source_identifier=ident,
                timestamp_utc=ts_utc,
                content=content,
                relevance=1.0 if sql_result.status == "ok" else 0.0,
                metadata={
                    "sql": sql_result.sql,
                    "table_names": sql_result.table_names,
                    "columns": sql_result.columns,
                    "row_count": sql_result.row_count,
                    "truncated": sql_result.truncated,
                    "execution_ms": sql_result.execution_ms,
                    "row_citations": effective_cites or [],
                },
            )
        )

    return records


def analyze_evidence(
    evidence_records: list[EvidenceRecord],
    document_result: DocumentSearchOutput | None,
    sql_result: SqlQueryOutput | None,
    analysis_goal: str = "",
) -> EvidenceAnalysis:
    """Tool C: Deterministically compare document and SQL evidence and detect discrepancies."""
    observations: list[str] = []
    hypotheses: list[str] = []
    numeric_comparisons: list[dict] = []
    non_comparable_comparisons: list[dict] = []
    conflicts: list[str] = []
    missing_information: list[str] = []

    doc_nums: list[tuple[str, dict]] = []
    if document_result is not None:
        if document_result.status == "ok":
            sources = sorted({c.source for c in document_result.chunks})
            observations.append(
                f"Retrieved {len(document_result.chunks)} document chunk(s) from: {', '.join(sources)}."
            )
            for chunk in document_result.chunks:
                for item in _extract_document_numbers(chunk.text):
                    doc_nums.append((chunk.source, item))
        elif document_result.status == "empty":
            missing_information.append("Document search returned no relevant indexed chunks.")
        elif document_result.status == "error":
            missing_information.append(f"Document retrieval failed: {document_result.error}")

    sql_summaries: dict[str, dict[str, float]] = {}
    if sql_result is not None:
        if sql_result.status == "ok":
            observations.append(
                f"SQL query over {', '.join(sql_result.table_names) or 'business tables'} "
                f"returned {sql_result.row_count} row(s)."
            )
            sql_summaries = _summarize_sql_numeric_columns(sql_result)
            for col, stats in sql_summaries.items():
                observations.append(
                    f"SQL numeric summary for '{col}': sum={stats['sum']}, "
                    f"min={stats['min']}, max={stats['max']}, avg={stats['avg']}."
                )
        elif sql_result.status == "no_rows":
            missing_information.append("SQL query executed successfully but returned 0 rows.")
        elif sql_result.status in ("empty_schema", "cannot_answer"):
            missing_information.append(
                sql_result.supporting_summary or "Structured database lacked required tables/columns."
            )
        elif sql_result.status == "error":
            missing_information.append(f"SQL tool failed: {sql_result.error}")

    # Deterministic numeric comparison ONLY between semantically compatible SQL and document metrics.
    if sql_summaries and doc_nums and sql_result is not None:
        sql_periods = _infer_sql_periods(sql_result)
        skipped_reasons: set[str] = set()
        seen_non_comp: set[tuple[str, str, str]] = set()
        for col, stats in sql_summaries.items():
            sql_val = stats["sum"] if stats["count"] > 1 else stats["max"]
            for doc_src, dnum in doc_nums:
                ok_compat, reason = _are_metrics_compatible(col, sql_result, dnum, sql_periods)
                if not ok_compat:
                    skipped_reasons.add(reason)
                    # Record substantial mismatched monetary/percentage pairs explicitly as NON_COMPARABLE_SCOPE
                    if dnum["unit"] in ("INR", "USD") and (dnum["value"] >= 1000 or dnum.get("basis") != "unspecified"):
                        sig = (col, doc_src, dnum["raw"])
                        if sig not in seen_non_comp and len(non_comparable_comparisons) < 10:
                            seen_non_comp.add(sig)
                            non_comparable_comparisons.append(
                                {
                                    "status": "NON_COMPARABLE_SCOPE",
                                    "sql_column": col,
                                    "sql_value": sql_val,
                                    "document_source": doc_src,
                                    "document_raw": dnum["raw"],
                                    "document_value": dnum["value"],
                                    "reason": reason,
                                    "difference": None,
                                    "pct_difference": None,
                                }
                            )
                    continue
                doc_val = dnum["value"]
                if sql_val == 0 and doc_val == 0:
                    continue
                diff = round(sql_val - doc_val, 4)
                pct_diff = round((diff / doc_val) * 100.0, 2) if doc_val != 0 else None
                comp = {
                    "status": "COMPARABLE",
                    "sql_column": col,
                    "sql_value": sql_val,
                    "document_source": doc_src,
                    "document_raw": dnum["raw"],
                    "document_value": doc_val,
                    "difference": diff,
                    "pct_difference": pct_diff,
                }
                numeric_comparisons.append(comp)
                if diff != 0 and len(numeric_comparisons) <= 5:
                    conflicts.append(
                        f"Numeric difference between SQL '{col}' ({sql_val}) and {doc_src} "
                        f"({dnum['raw']}): difference={diff}"
                        + (f" ({pct_diff}%)" if pct_diff is not None else "")
                        + "."
                    )
        if not numeric_comparisons and skipped_reasons:
            observations.append(
                "NON_COMPARABLE_SCOPE: No meaningful cross-source numeric comparison is possible across retrieved SQL and document metrics "
                f"({'; '.join(sorted(skipped_reasons)[:3])})."
            )

    # Check for SQL row differences when multiple comparable rows exist.
    if sql_result and len(sql_result.rows) >= 2 and sql_summaries:
        first_num_col = next(iter(sql_summaries))
        stats = sql_summaries[first_num_col]
        spread = round(stats["max"] - stats["min"], 4)
        if spread > 0:
            observations.append(
                f"Deterministic spread in SQL '{first_num_col}': max-min = {spread}."
            )

    if document_result and document_result.status == "ok" and sql_result and sql_result.status == "ok":
        hypotheses.append(
            "Any causal link between documented policies/events and SQL figures is an inferred "
            "hypothesis unless explicitly recorded across both sources."
        )

    # Summarize operational evidence from logs, emails, and Slack when present.
    for src_kind, label in (("log", "Log"), ("email", "Email"), ("slack", "Slack")):
        typed = [r for r in evidence_records if r.source_type == src_kind]
        if typed:
            cites = [r.source_reference for r in typed[:4] if r.source_reference]
            timestamps = sorted(r.timestamp_utc for r in typed if r.timestamp_utc)
            span = f" spanning {timestamps[0]} to {timestamps[-1]}" if timestamps else ""
            observations.append(
                f"Retrieved {len(typed)} {label} evidence item(s){span}"
                + (f" ({', '.join(cites)})" if cites else "")
                + "."
            )

    if analysis_goal and not observations:
        missing_information.append(f"Insufficient evidence collected to fulfill goal: {analysis_goal}")

    return EvidenceAnalysis(
        observations=observations,
        hypotheses=hypotheses,
        numeric_comparisons=numeric_comparisons[:10],
        non_comparable_comparisons=non_comparable_comparisons[:10],
        conflicts=conflicts,
        missing_information=missing_information,
    )
