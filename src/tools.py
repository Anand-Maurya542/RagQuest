from __future__ import annotations

from src.config import Settings
from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.orchestrator_schemas import (
    DocumentChunkRecord,
    DocumentSearchOutput,
    SqlQueryOutput,
)
from src.retrieval import retrieve_evidence
from src.sql_executor import _extract_table_references
from src.sql_qa import answer_sql_question
from src.vector_store import get_index_stats, get_vector_store

__all__ = [
    "search_documents",
    "query_business_database",
    "analyze_evidence",
    "build_evidence_records",
]


def search_documents(
    query: str,
    settings: Settings,
    vector_store=None,
    top_k: int | None = None,
    retrieve_fn=retrieve_evidence,
    get_store_fn=get_vector_store,
    get_stats_fn=get_index_stats,
) -> DocumentSearchOutput:
    """Tool A: Search existing Milestone 1 Document RAG knowledge base."""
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


def query_business_database(
    question: str,
    settings: Settings,
    sql_qa_fn=answer_sql_question,
    schema_tables=None,
) -> SqlQueryOutput:
    """Tool B: Reuse Milestone 2 NL-to-SQL assistant (read-only validated execution)."""
    clean_question = question.strip()
    if not clean_question:
        return SqlQueryOutput(
            status="error",
            question="",
            error="SQL question cannot be empty.",
        )

    try:
        res = sql_qa_fn(clean_question, settings, schema_tables=schema_tables)
        if not hasattr(res, "answer") or not hasattr(res, "rows"):
            raise TypeError(f"Malformed SQL tool output: got {type(res).__name__}.")
        if not isinstance(res.rows, list):
            raise TypeError("Malformed SQL tool output: 'rows' must be a list.")

        # One-shot self-repair if PostgreSQL reports an undefined column/table hint.
        if res.error and res.sql and "does not exist" in res.error.lower():
            repaired_q = (
                f"{clean_question}\n\n"
                f"Previous SQL failed with PostgreSQL error:\n{res.error[:500]}\n"
                "Fix the column or table name using ONLY exact names from the provided schema."
            )
            retry_res = sql_qa_fn(repaired_q, settings, schema_tables=schema_tables)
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
            supporting_summary=str(res.answer or ""),
            error=res.error,
        )
    except Exception as exc:
        return SqlQueryOutput(
            status="error",
            question=clean_question,
            error=str(exc),
        )
