from __future__ import annotations

from src.evaluation import check_citation_validity, load_eval_dataset, score_eval_case, summarize_eval_results
from src.orchestrator_schemas import (
    DocumentChunkRecord,
    DocumentSearchOutput,
    EvidenceRecord,
    QueryClassification,
    SqlQueryOutput,
)


def test_eval_dataset_has_at_least_20_cases_and_valid_structure() -> None:
    cases = load_eval_dataset()
    assert len(cases) >= 20
    categories = {c["category"] for c in cases}
    assert {"documents", "sql", "both", "direct", "missing_evidence"} <= categories
    for case in cases:
        assert case["id"]
        assert case["question"]
        assert case["expected_route"] in {"documents", "sql", "both", "direct"}


def test_citation_validity_catches_fabricated_ids() -> None:
    records = [
        EvidenceRecord(
            evidence_id="DOC-1",
            source_type="document",
            source_name="policy.pdf",
            source_reference="policy.pdf#p2 (chunk 0)",
            content="Mandatory KYC verified rule.",
        )
    ]
    good = check_citation_validity("Policy mandates KYC [DOC-1].", records)
    assert good["citation_valid"] is True
    assert good["fabricated_citations"] == []

    bad = check_citation_validity("Policy mandates KYC [DOC-1] and [SQL-99].", records)
    assert bad["citation_valid"] is False
    assert bad["fabricated_citations"] == ["SQL-99"]


def test_score_eval_case_and_summary_metrics() -> None:
    case = {
        "id": "Q-TEST",
        "category": "both",
        "question": "Check PAY-8801",
        "expected_route": "both",
        "expected_tools": ["search_documents", "query_business_database", "analyze_evidence"],
        "expected_doc_sources": ["policy.pdf"],
        "expected_doc_pages": [2],
        "expected_sql_tables": ["payouts"],
        "expected_facts": ["600,000", "VERIFIED"],
        "expect_abstention": False,
    }
    state = {
        "question": case["question"],
        "classification": QueryClassification(route="both"),
        "document_result": DocumentSearchOutput(
            status="ok",
            query="policy",
            chunks=[
                DocumentChunkRecord(
                    chunk_id="d1:c0",
                    source="policy.pdf",
                    file_type="pdf",
                    page=2,
                    text="Must be VERIFIED.",
                )
            ],
        ),
        "sql_result": SqlQueryOutput(
            status="ok",
            question="payouts",
            sql="SELECT gross_inr FROM biz.payouts",
            table_names=["biz.payouts"],
            rows=[{"gross_inr": 600000}],
            row_count=1,
        ),
        "evidence_records": [
            EvidenceRecord(
                evidence_id="DOC-1",
                source_type="document",
                source_name="policy.pdf",
                source_reference="policy.pdf#p2",
                content="Must be VERIFIED.",
            ),
            EvidenceRecord(
                evidence_id="SQL-1",
                source_type="sql",
                source_name="biz.payouts",
                source_reference="biz.payouts (1 row(s))",
                content="gross_inr=600000",
            ),
        ],
        "analysis": None,
        "tools_executed": ["search_documents", "query_business_database", "analyze_evidence"],
        "tool_status": {"search_documents": "ok", "query_business_database": "ok", "analyze_evidence": "ok"},
        "final_response": "Policy requires VERIFIED [DOC-1], while payout was 600000 [SQL-1].",
        "errors": [],
        "model_used": "gemini-3.5-flash",
    }

    scored = score_eval_case(case, state, latency_ms=123.4)
    assert scored["route_match"] is True
    assert scored["tools_match"] is True
    assert scored["doc_source_recall"] == 1.0
    assert scored["doc_page_hit"] is True
    assert scored["sql_table_recall"] == 1.0
    assert scored["fact_recall"] == 1.0
    assert scored["citation_valid"] is True

    summary = summarize_eval_results([scored])
    assert summary["route_accuracy"] == 1.0
    assert summary["citation_accuracy"] == 1.0
