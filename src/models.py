from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class IndexedFileResult:
    """Outcome of ingesting and indexing a single document."""

    source: str
    document_id: str
    status: Literal["indexed", "replaced", "skipped_unchanged", "skipped_empty"]
    chunk_count: int
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class EvidenceItem:
    """Traceable retrieved chunk paired with citation label and similarity score."""

    label: str
    source: str
    file_type: str
    page: int | None
    chunk_index: int | None
    start_index: int | None
    document_id: str | None
    score: float | None
    content: str


@dataclass(frozen=True)
class RagResponse:
    """Grounded answer paired with the exact retrieved evidence items."""

    answer: str
    evidence: list[EvidenceItem]
    index_empty: bool = False
    model_used: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class StructuredTableResult:
    """Outcome of loading a CSV or Excel sheet into a PostgreSQL business table."""

    source: str
    table_name: str
    status: Literal["loaded", "replaced", "skipped_unchanged"]
    row_count: int
    column_count: int
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TableSchemaInfo:
    """Inspected schema metadata for one structured business table."""

    table_name: str
    row_count: int
    columns: list[tuple[str, str]]
    sample_rows: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class SqlExecutionResult:
    """Validated read-only SQL execution output."""

    sql: str
    columns: list[str]
    rows: list[dict]
    row_count: int
    truncated: bool
    execution_ms: float


@dataclass(frozen=True)
class SqlAnswerResult:
    """Natural-language-to-SQL answer paired with executed SQL and tabular rows."""

    question: str
    sql: str | None
    answer: str
    columns: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    execution_ms: float | None = None
    model_used: str | None = None
    error: str | None = None
    schema_empty: bool = False


@dataclass(frozen=True)
class ToolTraceStep:
    """Recorded tool invocation from the Milestone 3 orchestrator."""

    step: int
    tool_name: str
    arguments: dict
    output_preview: str


@dataclass(frozen=True)
class InvestigationResult:
    """Multi-source investigation answer paired with full tool trace and citations."""

    question: str
    answer: str
    steps: list[ToolTraceStep] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    sql_queries: list[str] = field(default_factory=list)
    doc_evidence: list[EvidenceItem] = field(default_factory=list)
    model_used: str | None = None
    error: str | None = None
