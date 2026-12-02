from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

from src.orchestrator_schemas import (
    DocumentSearchOutput,
    EvidenceRecord,
    SqlQueryOutput,
)


class ProblemUnderstanding(BaseModel):
    """Structured decomposition of an open-ended business problem."""

    business_objective: str
    problem_category: str = Field(
        description="Domain category such as revenue_decline, customer_churn, product_performance, operational_inefficiency, security_incident, compliance_audit, etc."
    )
    relevant_entities: list[str] = Field(default_factory=list)
    relevant_metrics: list[str] = Field(default_factory=list)
    time_periods: list[str] = Field(default_factory=list)
    investigation_questions: list[str] = Field(default_factory=list)
    data_requirements: list[str] = Field(default_factory=list)

    @field_validator("business_objective", "problem_category", mode="before")
    @classmethod
    def _clean_str(cls, val: Any) -> str:
        return "" if val is None else str(val).strip()


class DataDiscoverySummary(BaseModel):
    """Inventory of available five-source MWI data, relationships, gaps, and quality checks."""

    document_sources: list[dict[str, Any]] = Field(default_factory=list)
    document_count: int = 0
    chunk_count: int = 0
    sql_tables: list[dict[str, Any]] = Field(default_factory=list)
    table_relationships: list[str] = Field(default_factory=list)
    log_files: list[dict[str, Any]] = Field(default_factory=list)
    email_count: int = 0
    email_attachment_count: int = 0
    slack_message_count: int = 0
    slack_channel_count: int = 0
    source_availability: dict[str, Any] = Field(default_factory=dict)
    missing_data_gaps: list[str] = Field(default_factory=list)
    data_quality_issues: list[str] = Field(default_factory=list)


class InvestigationHypothesis(BaseModel):
    """Testable business hypothesis kept strictly distinct from verified facts."""

    hypothesis_id: str
    statement: str
    required_evidence: str = ""
    status: Literal[
        "untested",
        "not_investigated",
        "supported",
        "confirmed",
        "refuted",
        "not_supported",
        "inconclusive",
    ] = "untested"
    evidence_note: str = ""


class InvestigationStepPlan(BaseModel):
    """One concrete investigation step targeting one or more of the five sources."""

    step_id: str
    subquestion: str
    source_type: Literal["documents", "sql", "both", "logs", "emails", "slack", "multi"] = "both"
    query_text: str
    expected_output: str = ""


class InvestigationPlan(BaseModel):
    """Structured research plan before executing tools."""

    main_question: str
    subquestions: list[str] = Field(default_factory=list)
    hypotheses: list[InvestigationHypothesis] = Field(default_factory=list)
    sources_to_consult: list[str] = Field(default_factory=list)
    planned_steps: list[InvestigationStepPlan] = Field(default_factory=list)
    planned_sql_operations: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)


class DeterministicAnalyticsResult(BaseModel):
    """All deterministic Python numerical analyses across gathered evidence."""

    period_comparisons: list[dict[str, Any]] = Field(default_factory=list)
    percentage_changes: list[dict[str, Any]] = Field(default_factory=list)
    trends: list[dict[str, Any]] = Field(default_factory=list)
    segment_comparisons: list[dict[str, Any]] = Field(default_factory=list)
    aggregate_metrics: list[dict[str, Any]] = Field(default_factory=list)
    correlations: list[dict[str, Any]] = Field(default_factory=list)
    missing_data_flags: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    non_comparable_scopes: list[dict[str, Any]] = Field(default_factory=list)


EvidenceClassification = Literal[
    "CONFIRMED",
    "CONFIRMED_FACT",
    "ANOMALY_DETECTED",
    "SUPPORTED",
    "SUPPORTED_HYPOTHESIS",
    "INCONCLUSIVE",
    "NOT_SUPPORTED",
    "POLICY_ONLY",
    "NON_COMPARABLE_SCOPE",
]
CompletionStatus = Literal["Complete", "Partially complete", "Incomplete", "Failed"]


class SourceExecutionRecord(BaseModel):
    """Per-source transparency record distinguishing availability, selection, execution, and results."""

    source_name: Literal["documents", "sql", "logs", "emails", "slack"]
    available: bool = False
    selected: bool = False
    executed: bool = False
    successful_calls: int = 0
    failed_calls: int = 0
    result_count: int = 0
    status: Literal[
        "relevant_evidence",
        "zero_results",
        "failed",
        "not_executed",
        "unavailable",
    ] = "unavailable"
    detail: str = ""


class ClaimEvidenceEntry(BaseModel):
    """Claim-to-evidence matrix entry preserving exact organizer source citations."""

    claim_id: str
    claim_text: str
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradictory_evidence_ids: list[str] = Field(default_factory=list)
    source_references: list[str] = Field(default_factory=list)
    classification: EvidenceClassification = "INCONCLUSIVE"
    confidence: Literal["high", "medium", "low"] = "medium"
    limitations: str = ""


class InvestigationQuestionAnswer(BaseModel):
    """Explicit answer row for the 10 mandatory security investigation questions."""

    question_number: int
    question: str
    classification: EvidenceClassification = "INCONCLUSIVE"
    answer: str
    source_references: list[str] = Field(default_factory=list)


class VerifiedFinding(BaseModel):
    """Traceable finding backed by exact evidence IDs, references, classification, and calculation notes."""

    finding_id: str
    claim: str
    evidence_ids: list[str] = Field(default_factory=list)
    contradictory_evidence_ids: list[str] = Field(default_factory=list)
    supporting_source: str
    source_reference: str
    page_or_sql_ref: str
    evidence_classification: EvidenceClassification = "INCONCLUSIVE"
    calculation_methodology: str = "Direct observation (no arithmetic transformation)"
    confidence: Literal["high", "medium", "low"] = "medium"
    limitations: str = ""


class ToolExecutionEntry(BaseModel):
    """Single recorded step in the iterative investigation execution log."""

    iteration: int
    step_id: str
    tool_name: str
    query: str
    status: str
    result_count: int = 0
    summary: str = ""


class InvestigationState(TypedDict):
    """Typed LangGraph state for Milestone 5 iterative business investigation."""

    investigation_id: str
    problem: str
    max_iterations: int
    iteration: int
    understanding: ProblemUnderstanding | None
    discovery: DataDiscoverySummary | None
    plan: InvestigationPlan | None
    planner_mode: str
    pending_steps: list[InvestigationStepPlan]
    document_results: list[DocumentSearchOutput]
    sql_results: list[SqlQueryOutput]
    comms_logs_records: list[EvidenceRecord]
    evidence_records: list[EvidenceRecord]
    utc_timeline: list[dict[str, Any]]
    analytics: DeterministicAnalyticsResult | None
    verified_findings: list[VerifiedFinding]
    claim_matrix: list[ClaimEvidenceEntry]
    question_answers: list[InvestigationQuestionAnswer]
    source_execution: list[SourceExecutionRecord]
    security_summary: dict[str, Any] | None
    financial_summary: dict[str, Any] | None
    infrastructure_summary: dict[str, Any] | None
    fraud_summary: dict[str, Any] | None
    dmca_summary: dict[str, Any] | None
    reconciliation_coverage: str
    evidence_counts: dict[str, int]
    finding_classification_counts: dict[str, int]
    raw_evidence_count: int
    deduplicated_evidence_count: int
    report_generation_status: str
    completion_status: CompletionStatus
    completion_reason: str
    tool_history: list[ToolExecutionEntry]
    selected_sources: list[str]
    needs_more_investigation: bool
    final_report: str
    errors: list[str]
    model_used: str | None
