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
