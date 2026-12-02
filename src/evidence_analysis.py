from __future__ import annotations

import re

from src.orchestrator_schemas import (
    DocumentSearchOutput,
    EvidenceAnalysis,
    EvidenceRecord,
    SqlQueryOutput,
)

_NUMBER_RE = re.compile(r"(?:₹|\$|INR\s*)?(-?\d[\d,]*(?:\.\d+)?)\s*(%)?", re.IGNORECASE)


def _extract_document_numbers(text: str) -> list[dict]:
    found: list[dict] = []
    for match in _NUMBER_RE.finditer(text):
        raw_num = match.group(1).replace(",", "")
        is_pct = bool(match.group(2))
        try:
            val = float(raw_num)
        except ValueError:
            continue
        # Skip tiny integers like section numbers or years unless percentage/currency-prefixed.
        prefix = text[max(0, match.start() - 2) : match.start() + 3]
        has_currency = any(sym in prefix for sym in ("₹", "$", "INR"))
        if is_pct or has_currency or abs(val) >= 100:
            if not (1900 <= val <= 2100 and val.is_integer() and not has_currency and not is_pct):
                found.append({"value": val, "is_pct": is_pct, "raw": match.group(0).strip()})
    return found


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
) -> list[EvidenceRecord]:
    """Normalize document chunks and SQL results into unified EvidenceRecord items."""
    records: list[EvidenceRecord] = []

    if document_result and document_result.chunks:
        for idx, chunk in enumerate(document_result.chunks, start=1):
            page_part = f"#p{chunk.page}" if chunk.page is not None else ""
            chunk_part = f" (chunk {chunk.chunk_index})" if chunk.chunk_index is not None else ""
            records.append(
                EvidenceRecord(
                    evidence_id=f"DOC-{idx}",
                    source_type="document",
                    source_name=chunk.source,
                    source_reference=f"{chunk.source}{page_part}{chunk_part}",
                    content=chunk.text,
                    metadata={
                        "file_type": chunk.file_type,
                        "page": chunk.page,
                        "chunk_id": chunk.chunk_id,
                        "chunk_index": chunk.chunk_index,
                        "score": chunk.score,
                    },
                )
            )

    if sql_result and sql_result.sql and sql_result.status in ("ok", "no_rows"):
        table_ref = ", ".join(sql_result.table_names) if sql_result.table_names else "business_database"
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
                source_name=table_ref,
                source_reference=f"{table_ref} ({sql_result.row_count} row(s))",
                content=content,
                metadata={
                    "sql": sql_result.sql,
                    "table_names": sql_result.table_names,
                    "columns": sql_result.columns,
                    "row_count": sql_result.row_count,
                    "truncated": sql_result.truncated,
                    "execution_ms": sql_result.execution_ms,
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

    # Deterministic numeric comparison between SQL column totals/values and document numbers.
    if sql_summaries and doc_nums:
        for col, stats in sql_summaries.items():
            sql_val = stats["sum"] if stats["count"] > 1 else stats["max"]
            col_is_pct = "pct" in col.lower() or "percent" in col.lower() or "rate" in col.lower()
            for doc_src, dnum in doc_nums:
                if col_is_pct != dnum["is_pct"]:
                    continue
                doc_val = dnum["value"]
                if sql_val == 0 and doc_val == 0:
                    continue
                diff = round(sql_val - doc_val, 4)
                pct_diff = round((diff / doc_val) * 100.0, 2) if doc_val != 0 else None
                comp = {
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
    elif analysis_goal and not observations:
        missing_information.append(f"Insufficient evidence collected to fulfill goal: {analysis_goal}")

    return EvidenceAnalysis(
        observations=observations,
        hypotheses=hypotheses,
        numeric_comparisons=numeric_comparisons[:10],
        conflicts=conflicts,
        missing_information=missing_information,
    )
