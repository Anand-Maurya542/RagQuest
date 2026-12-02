from __future__ import annotations

import re

from src.comms_logs import search_emails_data, search_logs_data, search_slack_data
from src.config import Settings
from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.llm import invoke_with_fallback
from src.orchestrator_schemas import (
    DocumentChunkRecord,
    DocumentSearchOutput,
    EvidenceRecord,
    SqlQueryOutput,
)
from src.prompts import SQL_ANSWER_SYSTEM_PROMPT, SQL_GENERATION_SYSTEM_PROMPT, build_sql_answer_prompt, build_sql_generation_prompt
from src.retrieval import retrieve_evidence
from src.sql_executor import _extract_table_references
from src.sql_qa import answer_sql_question, generate_sql_plan
from src.sql_schema import format_schema_for_prompt
from src.sqlite_executor import (
    execute_sqlite_readonly,
    get_sqlite_path,
    inspect_sqlite_schema,
)
from src.vector_store import get_index_stats, get_vector_store

_MD_HEADING_RE = re.compile(r"^#{1,4}\s+(.+)$", re.MULTILINE)

__all__ = [
    "search_documents",
    "query_business_database",
    "search_logs_tool",
    "search_emails_tool",
    "search_slack_tool",
    "analyze_evidence",
    "build_evidence_records",
]


def _extract_section_hint(text: str) -> str | None:
    m = _MD_HEADING_RE.search(text)
    if m:
        return m.group(1).strip()[:60]
    return None


def search_documents(
    query: str,
    settings: Settings,
    vector_store=None,
    top_k: int | None = None,
    retrieve_fn=retrieve_evidence,
    get_store_fn=get_vector_store,
    get_stats_fn=get_index_stats,
) -> DocumentSearchOutput:
    """Tool 1: Search Milestone 1 Document RAG knowledge base preserving [DOC: filename#p2] metadata."""
    clean_query = query.strip()
    if not clean_query:
        return DocumentSearchOutput(
            status="error",
            query="",
            error="Document search query cannot be empty.",
        )

    try:
        store = vector_store if vector_store is not None else get_store_fn()
        if vector_store is None and get_stats_fn is not None:
            stats = get_stats_fn(settings)
            if stats.get("chunk_count") == 0:
                return DocumentSearchOutput(
                    status="empty",
                    query=clean_query,
                    chunks=[],
                    error="No documents are currently indexed in PostgreSQL/pgvector.",
                )

        items = retrieve_fn(clean_query, store, settings, top_k=top_k)
        if not isinstance(items, list):
            raise TypeError(f"Malformed document retriever output: expected list, got {type(items).__name__}.")

        chunks: list[DocumentChunkRecord] = []
        for idx, item in enumerate(items):
            doc_id = getattr(item, "document_id", None) or getattr(item, "source", "doc")
            c_idx = getattr(item, "chunk_index", None)
            chunk_id = f"{doc_id}:c{c_idx if c_idx is not None else idx}"
            section = _extract_section_hint(str(item.content)) if item.page is None else None
            chunks.append(
                DocumentChunkRecord(
                    chunk_id=chunk_id,
                    source=str(item.source),
                    file_type=str(item.file_type),
                    page=item.page,
                    chunk_index=item.chunk_index,
                    start_index=item.start_index,
                    score=item.score,
                    text=str(item.content),
                    metadata={
                        "document_id": item.document_id,
                        "file_type": item.file_type,
                        "page": item.page,
                        "section": section,
                        "chunk_index": item.chunk_index,
                        "start_index": item.start_index,
                        "score": item.score,
                    },
                )
            )

        return DocumentSearchOutput(
            status="ok" if chunks else "empty",
            query=clean_query,
            chunks=chunks,
        )
    except Exception as exc:
        return DocumentSearchOutput(
            status="error",
            query=clean_query,
            chunks=[],
            error=str(exc),
        )


def _query_sqlite_nl(question: str, settings: Settings) -> tuple[SqlQueryOutput, list[str]]:
    db_path = get_sqlite_path(settings)
    tables = inspect_sqlite_schema(db_path, sample_limit=2)
    if not tables:
        return (
            SqlQueryOutput(
                status="empty_schema",
                question=question,
                supporting_summary="SQLite database has no tables.",
            ),
            [],
        )

    schema_text = format_schema_for_prompt(tables, "sqlite")
    allowed = {t.table_name for t in tables}

    last_err: str | None = None
    for attempt in range(2):
        q_prompt = question if attempt == 0 else (
            f"{question}\n\nPrevious SQL attempt failed:\n{last_err}\n"
            "Fix SQLite table/column names strictly from schema and use LIKE/LOWER(...) instead of ILIKE."
        )
        plan_obj, _, gen_err = generate_sql_plan(
            [
                (
                    "system",
                    SQL_GENERATION_SYSTEM_PROMPT
                    + "\nNote: Executing on SQLite; use unqualified table names and LIKE/LOWER(...) instead of ILIKE.",
                ),
                ("human", build_sql_generation_prompt(q_prompt, schema_text, settings.max_sql_rows)),
            ],
            settings,
        )
        if plan_obj is None:
            last_err = gen_err or "Structured SQL generation failed."
            continue

        if not plan_obj.can_answer or not plan_obj.sql:
            return (
                SqlQueryOutput(
                    status="cannot_answer",
                    question=question,
                    supporting_summary=plan_obj.reason or "Schema lacks needed columns.",
                ),
                [],
            )

        candidate_sql = re.sub(r"\bILIKE\b", "LIKE", str(plan_obj.sql).strip(), flags=re.IGNORECASE)
        try:
            exec_res, citations = execute_sqlite_readonly(
                candidate_sql, db_path, settings, allowed_tables=allowed
            )
            ans_text, _, _ = invoke_with_fallback(
                [
                    ("system", SQL_ANSWER_SYSTEM_PROMPT),
                    (
                        "human",
                        build_sql_answer_prompt(
                            question,
                            exec_res.sql,
                            exec_res.columns,
                            exec_res.rows,
                            exec_res.row_count,
                            exec_res.truncated,
                        ),
                    ),
                ],
                settings,
            )
            table_names = []
            for _, t in _extract_table_references(exec_res.sql):
                if t not in table_names:
                    table_names.append(t)
            return (
                SqlQueryOutput(
                    status="ok" if exec_res.row_count > 0 else "no_rows",
                    question=question,
                    sql=exec_res.sql,
                    table_names=table_names,
                    columns=exec_res.columns,
                    rows=exec_res.rows,
                    row_count=exec_res.row_count,
                    truncated=exec_res.truncated,
                    execution_ms=exec_res.execution_ms,
                    supporting_summary=ans_text or f"SQLite query returned {exec_res.row_count} row(s).",
                    row_citations=citations,
                ),
                citations,
            )
        except Exception as exc:
            last_err = str(exc)
            if "no such column" in last_err.lower() or "no such table" in last_err.lower():
                continue
            return SqlQueryOutput(status="error", question=question, sql=candidate_sql, error=last_err), []

    return SqlQueryOutput(status="error", question=question, error=last_err), []


def query_business_database(
    question: str,
    settings: Settings,
    sql_qa_fn=None,
    schema_tables=None,
    prefer_sqlite: bool = True,
) -> SqlQueryOutput:
    """Tool 2: Read-only database querying preferring organizer SQLite DB when present."""
    clean_question = question.strip()
    if not clean_question:
        return SqlQueryOutput(status="error", question="", error="SQL question cannot be empty.")

    db_path = get_sqlite_path(settings)
    if sql_qa_fn is None and prefer_sqlite and db_path.exists():
        try:
            out, citations = _query_sqlite_nl(clean_question, settings)
            if citations and out.supporting_summary:
                out = out.model_copy(
                    update={"supporting_summary": f"{out.supporting_summary} {' '.join(citations[:8])}"}
                )
            return out
        except Exception as exc:
            return SqlQueryOutput(status="error", question=clean_question, error=str(exc))

    qa_fn = sql_qa_fn or answer_sql_question
    try:
        res = qa_fn(clean_question, settings, schema_tables=schema_tables)
        if not hasattr(res, "answer") or not hasattr(res, "rows"):
            raise TypeError(f"Malformed SQL tool output: got {type(res).__name__}.")
        if not isinstance(res.rows, list):
            raise TypeError("Malformed SQL tool output: 'rows' must be a list.")

        if res.error and res.sql and "does not exist" in res.error.lower():
            repaired_q = (
                f"{clean_question}\n\n"
                f"Previous SQL failed with PostgreSQL error:\n{res.error[:500]}\n"
                "Fix the column or table name using ONLY exact names from the provided schema."
            )
            retry_res = qa_fn(repaired_q, settings, schema_tables=schema_tables)
            if hasattr(retry_res, "answer") and hasattr(retry_res, "rows"):
                res = retry_res

        table_names: list[str] = []
        if res.sql:
            for ref_schema, ref_table in _extract_table_references(res.sql):
                full_name = f"{ref_schema or settings.sql_schema_name}.{ref_table}"
                if full_name not in table_names:
                    table_names.append(full_name)

        if res.schema_empty:
            status = "empty_schema"
        elif res.error:
            status = "error"
        elif res.sql is None:
            status = "cannot_answer"
        elif res.row_count == 0:
            status = "no_rows"
        else:
            status = "ok"

        return SqlQueryOutput(
            status=status,
            question=clean_question,
            sql=res.sql,
            table_names=table_names,
            columns=list(res.columns or []),
            rows=list(res.rows),
            row_count=int(res.row_count),
            truncated=bool(res.truncated),
            execution_ms=res.execution_ms,
            row_citations=list(getattr(res, "row_citations", []) or []),
            supporting_summary=str(res.answer or ""),
            error=res.error,
        )
    except Exception as exc:
        return SqlQueryOutput(status="error", question=clean_question, error=str(exc))


def search_logs_tool(
    query: str,
    settings: Settings,
    filename: str = "",
    limit: int = 15,
) -> list[EvidenceRecord]:
    """Tool 3: Search system, ACL, moderation, payment, and ingest logs preserving [LOG: file:line]."""
    hits = search_logs_data(query, settings.data_dir, filename=filename, limit=limit)
    records: list[EvidenceRecord] = []
    for idx, h in enumerate(hits, start=1):
        records.append(
            EvidenceRecord(
                evidence_id=f"LOG-{idx}",
                source_type="log",
                source_file=h["file"],
                source_name=h["file"],
                source_reference=h["citation"],
                source_identifier=f"{h['file']}:{h['line_number']}",
                timestamp_utc=h.get("timestamp_utc"),
                content=h["line"],
                relevance=h.get("relevance"),
                metadata={
                    "line_number": h["line_number"],
                    "event_type": h.get("event_type"),
                    **h.get("metadata", {}),
                },
            )
        )
    return records


def search_emails_tool(
    query: str,
    settings: Settings,
    limit: int = 10,
) -> list[EvidenceRecord]:
    """Tool 4: Search emails.json and attachments preserving [EMAIL: email_id]."""
    hits = search_emails_data(query, settings.data_dir, limit=limit)
    records: list[EvidenceRecord] = []
    for idx, h in enumerate(hits, start=1):
        att_txt = ""
        if h.get("attachment_excerpts"):
            att_txt = "\nAttachments:\n" + "\n".join(
                f"[{name}]: {txt}" for name, txt in h["attachment_excerpts"].items()
            )
        content = (
            f"Subject: {h.get('subject')}\n"
            f"Thread: {h.get('thread_id')} | From: {h.get('sender')} -> {h.get('recipients')}\n"
            f"UTC: {h.get('timestamp_utc')}\n"
            f"Body: {h.get('body')}{att_txt}"
        )
        records.append(
            EvidenceRecord(
                evidence_id=f"EMAIL-{idx}",
                source_type="email",
                source_file="emails.json",
                source_name="emails.json",
                source_reference=h["citation"],
                source_identifier=str(h["email_id"]),
                timestamp_utc=h.get("timestamp_utc"),
                content=content,
                relevance=h.get("relevance"),
                metadata={
                    "email_id": h.get("email_id"),
                    "thread_id": h.get("thread_id"),
                    "thread_email_ids": h.get("thread_email_ids", []),
                    "sender": h.get("sender"),
                    "recipients": h.get("recipients"),
                    "attachments": h.get("attachments", []),
                },
            )
        )
    return records


def search_slack_tool(
    query: str,
    settings: Settings,
    channel: str = "",
    limit: int = 15,
) -> list[EvidenceRecord]:
    """Tool 5: Search Slack channels/users/messages preserving [SLACK: message_id]."""
    hits = search_slack_data(query, settings.data_dir, channel=channel, limit=limit)
    records: list[EvidenceRecord] = []
    for idx, h in enumerate(hits, start=1):
        reply_flag = " (thread reply)" if h.get("is_thread_reply") else ""
        content = (
            f"{h.get('channel')} ({h.get('channel_id')}) | {h.get('author')} "
            f"[{h.get('emp_id')}, {h.get('role')}]{reply_flag} @ {h.get('timestamp_utc')}:\n"
            f"{h.get('text')}"
        )
        records.append(
            EvidenceRecord(
                evidence_id=f"SLACK-{idx}",
                source_type="slack",
                source_file="messages.json",
                source_name="messages.json",
                source_reference=h["citation"],
                source_identifier=str(h["message_id"]),
                timestamp_utc=h.get("timestamp_utc"),
                content=content,
                relevance=h.get("relevance"),
                metadata={
                    "message_id": h.get("message_id"),
                    "channel_id": h.get("channel_id"),
                    "channel": h.get("channel"),
                    "thread_ts": h.get("thread_ts"),
                    "is_thread_reply": h.get("is_thread_reply"),
                    "emp_id": h.get("emp_id"),
                    "author": h.get("author"),
                },
            )
        )
    return records
