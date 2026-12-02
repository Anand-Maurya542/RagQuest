from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.orchestrator_schemas import (
    DocumentSearchOutput,
    EvidenceAnalysis,
    EvidenceRecord,
    QueryClassification,
    SqlQueryOutput,
)


def test_query_classification_validation_and_normalization() -> None:
    qc = QueryClassification(
        route="both",
        document_query="  onboarding KYC rules  ",
        sql_question="  Q3 creator payouts  ",
        analysis_goal=None,
        explanation="  Needs policy and database records.  ",
    )
    assert qc.route == "both"
    assert qc.document_query == "onboarding KYC rules"
    assert qc.sql_question == "Q3 creator payouts"
    assert qc.analysis_goal == ""
    assert qc.explanation == "Needs policy and database records."

    with pytest.raises(ValidationError):
        QueryClassification(route="invalid_route")


def test_tool_and_evidence_models_validate_cleanly() -> None:
    doc_out = DocumentSearchOutput(status="empty", query="annual report")
    assert doc_out.chunks == []

    sql_out = SqlQueryOutput(
        status="ok",
        question="Total payout?",
        sql="SELECT SUM(net_inr) FROM biz.payouts",
        table_names=["biz.payouts"],
        columns=["sum"],
        rows=[{"sum": 420000}],
        row_count=1,
    )
    assert sql_out.row_count == 1

    ev = EvidenceRecord(
        evidence_id="DOC-1",
        source_type="document",
        source_name="policy.pdf",
        source_reference="policy.pdf#p2 (chunk 1)",
        content="KYC must be VERIFIED.",
        metadata={"page": 2},
    )
    assert ev.source_type == "document"

    analysis = EvidenceAnalysis(observations=["SQL shows PENDING status."])
    assert len(analysis.observations) == 1
