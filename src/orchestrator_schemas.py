from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

QueryRoute = Literal["documents", "sql", "both", "direct"]


class QueryClassification(BaseModel):
    """Structured routing decision produced by Gemini for a user question."""

    route: QueryRoute
    document_query: str = Field(
        default="",
        description="Focused search query for unstructured documents when route is 'documents' or 'both'.",
    )
    sql_question: str = Field(
        default="",
        description="Natural-language database question when route is 'sql' or 'both'.",
    )
    analysis_goal: str = Field(
        default="",
        description="What cross-source comparison or synthesis is needed to answer the user.",
    )
    explanation: str = Field(
        default="",
        description="Brief rationale explaining why this route was selected.",
    )

    @field_validator("document_query", "sql_question", "analysis_goal", "explanation", mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()


class DocumentChunkRecord(BaseModel):
    """Validated document chunk returned by Tool A (search_documents)."""

    chunk_id: str
    source: str
    file_type: str
    page: int | None = None
    chunk_index: int | None = None
    start_index: int | None = None
    score: float | None = None
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentSearchOutput(BaseModel):
    """Validated output from Tool A (search_documents)."""

    status: Literal["ok", "empty", "error"]
    query: str
    chunks: list[DocumentChunkRecord] = Field(default_factory=list)
    error: str | None = None


class SqlQueryOutput(BaseModel):
    """Validated output from Tool B (query_business_database)."""

    status: Literal["ok", "empty_schema", "no_rows", "cannot_answer", "error"]
    question: str
    sql: str | None = None
    table_names: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    execution_ms: float | None = None
    supporting_summary: str = ""
    error: str | None = None


class EvidenceRecord(BaseModel):
    """Unified evidence item normalizing both document chunks and SQL results."""

    evidence_id: str
    source_type: Literal["document", "sql"]
    source_name: str
    source_reference: str
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceAnalysis(BaseModel):
    """Deterministic analytical output produced by Tool C (analyze_evidence)."""

    observations: list[str] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)
    numeric_comparisons: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class OrchestratorState(TypedDict):
    """Typed LangGraph StateGraph state containing non-duplicated orchestration data."""

    question: str
    classification: QueryClassification | None
    document_result: DocumentSearchOutput | None
    sql_result: SqlQueryOutput | None
    evidence_records: list[EvidenceRecord]
    analysis: EvidenceAnalysis | None
    tools_executed: list[str]
    tool_status: dict[str, str]
    final_response: str
    errors: list[str]
    model_used: str | None
