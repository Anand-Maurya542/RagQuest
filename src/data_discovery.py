from __future__ import annotations

import re

from src.comms_logs import get_five_source_availability
from src.config import Settings
from src.investigation_schemas import DataDiscoverySummary, ProblemUnderstanding
from src.models import TableSchemaInfo
from src.sql_schema import inspect_business_schema
from src.sqlite_executor import get_sqlite_path, inspect_sqlite_schema
from src.vector_store import get_index_stats

_DATE_RANGE_RE = re.compile(r"(20\d{2}|19\d{2})[-/](\d{1,2})")


def infer_table_relationships(tables: list[TableSchemaInfo]) -> list[str]:
    """Identify candidate join keys across business tables based on shared *_id columns."""
    id_owners: dict[str, list[str]] = {}
    for tbl in tables:
        for col_name, _ in tbl.columns:
            low = col_name.lower()
            if low.endswith("_id") or low == "id":
                id_owners.setdefault(low, []).append(tbl.table_name)

    relationships: list[str] = []
    for col_name, tbl_names in sorted(id_owners.items()):
        if len(tbl_names) >= 2:
            relationships.append(f"Shared key '{col_name}' across: {', '.join(tbl_names)}")

    # Common semantic foreign keys (e.g., owner_id / approved_by -> employees.emp_id)
    table_cols = {t.table_name: {c.lower() for c, _ in t.columns} for t in tables}
    if "employees" in table_cols and "emp_id" in table_cols["employees"]:
        for t_name, cols in sorted(table_cols.items()):
            if t_name == "employees":
                continue
            for fk in ("owner_id", "approved_by", "lead_emp_id", "analyst_id", "manager_id"):
                if fk in cols:
                    relationships.append(f"{t_name}.{fk} -> employees.emp_id")

    return relationships


def detect_invalid_time_periods(time_periods: list[str]) -> list[str]:
    """Flag obviously malformed or inverted date strings in requested time periods."""
    issues: list[str] = []
    for period in time_periods:
        matches = _DATE_RANGE_RE.findall(period)
        for yr_str, mo_str in matches:
            yr, mo = int(yr_str), int(mo_str)
            if mo < 1 or mo > 12:
                issues.append(f"Invalid month in requested time period: '{period}'.")
            if yr > 2030 or yr < 2000:
                issues.append(f"Suspicious year in requested time period: '{period}'.")
        if len(matches) >= 2:
            start_ym = (int(matches[0][0]), int(matches[0][1]))
            end_ym = (int(matches[1][0]), int(matches[1][1]))
            if start_ym > end_ym:
                issues.append(f"Inverted date range (start after end): '{period}'.")
    return issues


def discover_available_data(
    understanding: ProblemUnderstanding | None,
    settings: Settings,
    doc_stats_fn=get_index_stats,
    schema_fn=inspect_business_schema,
) -> DataDiscoverySummary:
    """Inspect indexed documents and PostgreSQL business schema without modifying data."""
    missing_gaps: list[str] = []
    quality_issues: list[str] = []

    try:
        doc_stats = doc_stats_fn(settings)
        doc_sources = list(doc_stats.get("sources", []))
        doc_count = int(doc_stats.get("document_count", 0))
        chunk_count = int(doc_stats.get("chunk_count", 0))
    except Exception as exc:
        doc_sources = []
        doc_count = 0
        chunk_count = 0
        missing_gaps.append(f"Document vector store unavailable during discovery: {exc}")

    if chunk_count == 0:
        missing_gaps.append("No unstructured documents are indexed in pgvector.")

    # Discover all 5 sources dynamically from the workspace data directory & SQLite.
    try:
        five_avail = get_five_source_availability(settings)
    except Exception:
        five_avail = {}

    sqlite_path = get_sqlite_path(settings)
    try:
        if schema_fn is inspect_business_schema and sqlite_path.exists():
            sql_tables_info = inspect_sqlite_schema(sqlite_path, sample_limit=3)
        else:
            sql_tables_info = schema_fn(settings, sample_limit=3)
    except Exception as exc:
        sql_tables_info = []
        missing_gaps.append(f"SQL schema inspection failed during discovery: {exc}")

    if not sql_tables_info:
        missing_gaps.append(f"No structured business tables loaded in schema '{settings.sql_schema_name}' or SQLite.")

    sql_summary: list[dict] = []
    searchable_catalog_tokens: set[str] = set()
    for src in doc_sources:
        searchable_catalog_tokens.update(str(src.get("source", "")).lower().replace("_", " ").replace(".", " ").split())

    log_files = list(five_avail.get("logs", {}).get("breakdown", []))
    for lf in log_files:
        searchable_catalog_tokens.update(str(lf.get("file", "")).lower().replace("_", " ").replace(".", " ").split())
    if five_avail.get("logs", {}).get("available"):
        searchable_catalog_tokens.update({"logs", "log", "rtmp", "acl", "gateway", "infra"})
    if five_avail.get("emails", {}).get("available"):
        searchable_catalog_tokens.update({"email", "emails", "mail", "attachment", "dmca"})
    if five_avail.get("slack", {}).get("available"):
        searchable_catalog_tokens.update({"slack", "messages", "channel", "thread"})

    for tbl in sql_tables_info:
        sql_summary.append(
            {
                "table_name": tbl.table_name,
                "row_count": tbl.row_count,
                "columns": [{"name": c, "type": t} for c, t in tbl.columns],
            }
        )
        searchable_catalog_tokens.update(tbl.table_name.lower().split("_"))
        for c, _ in tbl.columns:
            searchable_catalog_tokens.update(c.lower().split("_"))

        if tbl.row_count == 0:
            quality_issues.append(f"Table '{tbl.table_name}' has 0 rows.")
        if tbl.sample_rows:
            null_cols = [
                col
                for col, _ in tbl.columns
                if all(row.get(col) is None for row in tbl.sample_rows)
            ]
            if null_cols:
                quality_issues.append(
                    f"Table '{tbl.table_name}' has all-NULL values in sample rows for column(s): {', '.join(null_cols)}."
                )

    relationships = infer_table_relationships(sql_tables_info)

    if understanding is not None:
        quality_issues.extend(detect_invalid_time_periods(understanding.time_periods))
        for req in understanding.data_requirements:
            req_tokens = {
                tok for tok in re.split(r"[^a-z0-9]+", req.lower()) if len(tok) >= 4
            }
            if req_tokens and not (req_tokens & searchable_catalog_tokens):
                missing_gaps.append(
                    f"Requested data requirement '{req}' has no obvious matching table/column or document filename."
                )

    return DataDiscoverySummary(
        document_sources=doc_sources,
        document_count=doc_count,
        chunk_count=chunk_count,
        sql_tables=sql_summary,
        table_relationships=relationships,
        log_files=log_files,
        email_count=int(five_avail.get("emails", {}).get("emails", 0)),
        email_attachment_count=int(five_avail.get("emails", {}).get("attachments", 0)),
        slack_message_count=int(five_avail.get("slack", {}).get("messages", 0)),
        slack_channel_count=int(five_avail.get("slack", {}).get("channels", 0)),
        source_availability=five_avail,
        missing_data_gaps=missing_gaps,
        data_quality_issues=quality_issues,
    )
