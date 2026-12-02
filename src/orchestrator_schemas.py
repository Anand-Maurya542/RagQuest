from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

QueryRoute = Literal["documents", "sql", "both", "direct", "logs", "emails", "slack", "multi"]
SourceToolName = Literal["documents", "sql", "logs", "emails", "slack"]


class QueryClassification(BaseModel):
    """Structured routing decision produced by Gemini across all 5 MWI sources."""

    route: QueryRoute
    selected_tools: list[SourceToolName] = Field(
        default_factory=list,
        description="Specific subset of sources to query: documents, sql, logs, emails, slack.",
    )
    document_query: str = Field(
        default="",
        description="Focused search query for unstructured documents when documents are needed.",
    )
    sql_question: str = Field(
        default="",
        description="Natural-language database question when SQLite/SQL is needed.",
    )
    comms_logs_query: str = Field(
        default="",
        description="Keyword query for logs, emails, or Slack when those sources are selected.",
    )
    analysis_goal: str = Field(
        default="",
        description="What cross-source comparison or synthesis is needed to answer the user.",
    )
    explanation: str = Field(
        default="",
        description="Brief rationale explaining why this route and tools were selected.",
    )

    @field_validator("document_query", "sql_question", "comms_logs_query", "analysis_goal", "explanation", mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    def model_post_init(self, __context: Any) -> None:
        if not self.selected_tools:
            if self.route == "documents":
                self.selected_tools = ["documents"]
            elif self.route == "sql":
                self.selected_tools = ["sql"]
            elif self.route == "both":
                self.selected_tools = ["documents", "sql"]
            elif self.route in ("logs", "emails", "slack"):
                self.selected_tools = [self.route]  # type: ignore[list-item]
            elif self.route == "multi":
                self.selected_tools = ["documents", "sql", "logs", "emails", "slack"]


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


class SqlGenerationPlan(BaseModel):
    """Structured NL-to-SQL generation plan validated before read-only execution."""

    can_answer: bool
    sql: str | None = None
    reason: str = ""

    @field_validator("sql", mode="before")
    @classmethod
    def _clean_sql(cls, val: Any) -> str | None:
        if val is None:
            return None
        cleaned = str(val).replace("\r", " ").strip()
        return cleaned or None

    @field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, val: Any) -> str:
        return "" if val is None else str(val).strip()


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
    row_citations: list[str] = Field(default_factory=list)
    error: str | None = None


class EvidenceRecord(BaseModel):
    """Unified evidence item normalizing all 5 MWI source types with exact organizer citations."""

    evidence_id: str
    source_type: Literal["document", "sql", "log", "email", "slack"]
    source_file: str = ""
    source_name: str = ""
    source_reference: str
    source_identifier: str = ""
    timestamp_utc: str | None = None
    content: str
    relevance: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def model_post_init(self, __context: Any) -> None:
        if not self.source_file and self.source_name:
            self.source_file = self.source_name
        elif not self.source_name and self.source_file:
            self.source_name = self.source_file
        if not self.source_identifier:
            self.source_identifier = self.source_reference


class EvidenceAnalysis(BaseModel):
    """Deterministic analytical output produced by Tool C (analyze_evidence)."""

    observations: list[str] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)
    numeric_comparisons: list[dict[str, Any]] = Field(default_factory=list)
    non_comparable_comparisons: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class OrchestratorState(TypedDict):
    """Typed LangGraph StateGraph state containing non-duplicated orchestration data."""

    question: str
    classification: QueryClassification | None
    document_result: DocumentSearchOutput | None
    sql_result: SqlQueryOutput | None
    comms_logs_records: list[EvidenceRecord]
    evidence_records: list[EvidenceRecord]
    analysis: EvidenceAnalysis | None
    tools_executed: list[str]
    tool_status: dict[str, str]
    final_response: str
    errors: list[str]
    model_used: str | None
