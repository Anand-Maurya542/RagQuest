from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from src.comms_logs import search_emails_data, search_logs_data, search_slack_data
from src.config import Settings
from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.financial_reconciliation import (
    filter_unrelated_security_evidence,
    format_payout_mismatch_table,
    reconcile_payouts_and_commissions,
    reconcile_transactions_with_gateway,
    run_full_financial_reconciliation,
)
from src.investigation_graph import run_business_investigation
from src.investigation_schemas import (
    InvestigationHypothesis,
    InvestigationPlan,
    InvestigationStepPlan,
    ProblemUnderstanding,
)
from src.orchestrator_schemas import (
    DocumentChunkRecord,
    DocumentSearchOutput,
    EvidenceRecord,
    SqlQueryOutput,
)


def _repo_settings(data_dir: Path | None = None) -> Settings:
    root = data_dir or Path("data").resolve()
    return Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/business_ai",
        vector_table_name="document_chunks",
        chunk_size=1000,
        chunk_overlap=200,
        retrieval_top_k=5,
        max_upload_mb=20,
        documents_dir=root / "documents",
        data_dir=root,
    )


class _StubLLM:
    def __init__(self, out):
        self._out = out

    def invoke(self, _messages):
        if isinstance(self._out, Exception):
            raise self._out
        if isinstance(self._out, str):
            return SimpleNamespace(content=self._out)
        return self._out


def test_transaction_gateway_matching_duplicates_missing_refunds_and_reversals():
    txns = [
        {"txn_id": "T1", "amount_inr": 500.0, "status": "COMPLETED"},
        {"txn_id": "T2", "amount_inr": 1000.0, "status": "COMPLETED"},  # missing gateway
        {"txn_id": "T3", "amount_inr": 700.0, "status": "COMPLETED"},   # dup capture
        {"txn_id": "T4", "amount_inr": 900.0, "status": "FAILED_REVERSAL"},  # exact failed reversal
        {"txn_id": "T5", "amount_inr": 300.0, "status": "REFUNDED"},    # clean refund
        {"txn_id": "T6", "amount_inr": 450.0, "status": "COMPLETED"},   # amount mismatch + delayed settlement
    ]
    gw = [
        {"txn_id": "T1", "gateway_ref": "G1", "event_type": "PAYMENT_CAPTURED", "amount_inr": "500.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T1", "gateway_ref": "G1", "event_type": "SETTLEMENT_POSTED", "amount_inr": "500.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T3", "gateway_ref": "G3", "event_type": "PAYMENT_CAPTURED", "amount_inr": "700.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T3", "gateway_ref": "G3", "event_type": "PAYMENT_CAPTURED", "amount_inr": "700.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T3", "gateway_ref": "G3", "event_type": "SETTLEMENT_POSTED", "amount_inr": "700.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T4", "gateway_ref": "G4", "event_type": "REFUND_INIT", "amount_inr": "900.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T4", "gateway_ref": "G4", "event_type": "CHARGEBACK_REVERSAL", "amount_inr": "900.00", "status": "FAILED", "error_code": "PG_ERR_4092"},
        {"txn_id": "T5", "gateway_ref": "G5", "event_type": "PAYMENT_CAPTURED", "amount_inr": "300.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T5", "gateway_ref": "G5", "event_type": "REFUND_INIT", "amount_inr": "300.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T6", "gateway_ref": "G6", "event_type": "PAYMENT_CAPTURED", "amount_inr": "400.00", "status": "SUCCESS", "error_code": ""},
        {"txn_id": "T_ORPHAN", "gateway_ref": "G9", "event_type": "PAYMENT_CAPTURED", "amount_inr": "120.00", "status": "SUCCESS", "error_code": ""},
    ]
    res = reconcile_transactions_with_gateway(txns, gw)
    c = res["counts_by_exception"]
    assert c["MATCHED"] == 2  # T1 and T5
    assert c["MISSING_GATEWAY_RECORD"] == 1  # T2
    assert c["DUPLICATE_EVENT"] == 1  # T3
    assert c["FAILED_REVERSAL"] == 1  # T4
    assert c["AMOUNT_MISMATCH"] == 1  # T6
    assert c["DELAYED_SETTLEMENT"] == 1  # T6 lacks settlement
    assert c["MISSING_TRANSACTION_RECORD"] == 1  # T_ORPHAN
    assert len(res["pg_err_4092_cases"]) == 1
    assert res["pg_err_4092_cases"][0]["local_txn_status"] == "FAILED_REVERSAL"


def test_payout_and_agency_commission_reconciliation_and_mwi_real_data():
    creators = {
        "CR-1": {"creator_id": "CR-1", "tier": "Partner", "ad_split_pct": 70, "agency_id": "AG-1"},
        "CR-2": {"creator_id": "CR-2", "tier": "Partner", "ad_split_pct": 80, "agency_id": "AG-2"},
    }
    agencies = {
        "AG-1": {"agency_id": "AG-1", "name": "A1", "commission_pct": 15.0},
        "AG-2": {"agency_id": "AG-2", "name": "A2", "commission_pct": 18.0},
    }
    payouts = [
        {"payout_id": "P1", "creator_id": "CR-1", "gross_inr": 10000.0, "platform_fee_inr": 3000.0, "net_inr": 7000.0, "status": "PAID"},
        {"payout_id": "P2", "creator_id": "CR-1", "gross_inr": 10000.0, "platform_fee_inr": 1000.0, "net_inr": 9000.0, "status": "PAID"},  # 10% instead of 30%
        {"payout_id": "P3", "creator_id": "CR-2", "gross_inr": 10000.0, "platform_fee_inr": 3000.0, "net_inr": 7000.0, "status": "PAID"},  # 30% instead of 20%
    ]
    prec = reconcile_payouts_and_commissions(payouts, creators, agencies)
    assert prec["matched_payouts"] == 1
    assert prec["mismatch_count"] == 2
    assert prec["agency_summary"]["AG-1"]["commission_pct"] == 15.0

    # Verify against actual MWI dataset (7 PG_ERR_4092, 11 PAYOUT_MISMATCH, OVR-104)
    settings = _repo_settings()
    full = run_full_financial_reconciliation(settings.data_dir)
    assert full["payment_gateway_csv_exists"] is True
    assert full["transaction_reconciliation"]["total_transactions"] == 2500
    assert full["transaction_reconciliation"]["coverage_pct"] == 100.0
    assert len(full["transaction_reconciliation"]["pg_err_4092_cases"]) == 7
    assert all(c["local_txn_status"] == "FAILED_REVERSAL" for c in full["transaction_reconciliation"]["pg_err_4092_cases"])
    assert full["payout_reconciliation"]["mismatch_count"] == 11
    assert full["payout_reconciliation"]["ovr_104_record"]["override_id"] == "OVR-104"
    assert full["gifting_ag9_stats"]["clustered_subnet_events"] == 180
    assert full["gifting_ag9_stats"]["clustered_subnet_amount_inr"] == 1485000.0


def test_arbitrary_document_numbers_and_incompatible_units_or_periods_not_flagged():
    # Document with -2026, -8601, Section 194J / 194O, PG_ERR_4092, ISO-8601 must produce 0 fake contradictions
    doc_out = DocumentSearchOutput(
        status="ok",
        query="payment gateway specs",
        chunks=[
            DocumentChunkRecord(
                chunk_id="d1",
                source="Payment_Gateway_Integration_Spec.pdf",
                file_type="pdf",
                page=3,
                text=(
                    "Q4 2026 Settlement Spec (ISO-8601 timestamps): TDS Section 194J / 194O withholding applies. "
                    "Handle PG_ERR_4092 escalations within 50 settlement batches (<2s latency). INC-2026-019 PRJ-11."
                ),
            ),
            DocumentChunkRecord(
                chunk_id="d2",
                source="Q3_Summary.pdf",
                file_type="pdf",
                page=1,
                text="Q3 net payout revenue totaled ₹500,000 in July 2026 (2.5% USD reserve).",
            ),
            DocumentChunkRecord(
                chunk_id="d3",
                source="Trust_and_Safety_Anti_Fraud_Policy.pdf",
                file_type="pdf",
                page=2,
                text="2. IP Subnet Diversity: check tight /24 subnet burst. 3. Event Corroboration. 4. Partner 70/30 and 60/40 splits.",
            ),
        ],
    )
    sql_out = SqlQueryOutput(
        status="ok",
        question="Total October and November Q4 transactions",
        sql="SELECT SUM(amount_inr) AS total_txn, SUM(gross_inr) AS total_gross_payout, created_at FROM transactions GROUP BY created_at",
        table_names=["transactions", "payouts"],
        columns=["total_txn", "total_gross_payout", "created_at"],
        rows=[
            {"total_txn": 11300431.0, "total_gross_payout": 29970000.0, "created_at": "2026-10-15T10:00:00Z"},
            {"total_txn": 200000.0, "total_gross_payout": 500000.0, "created_at": "2026-11-15T10:00:00Z"},
        ],
        row_count=2,
    )
    recs = build_evidence_records(doc_out, sql_out)
    analysis = analyze_evidence(recs, doc_out, sql_out, analysis_goal="Reconcile Q4 totals")
    # Neither -2026, -8601, 194, 4092 NOR Q3 ₹500,000 vs Q4 SQL may trigger bogus contradictions!
    assert analysis.conflicts == []
    assert analysis.numeric_comparisons == []


def test_cross_investigation_isolation_and_relevant_financial_logs_emails_slack():
    settings = _repo_settings()

    # 1. Confirm Scenario 2 financial searches retrieve payment_gateway.csv, EM-0031, EM-0032, EM-0072, Slack fraud/payouts — NOT cloud ACLs
    log_hits = search_logs_data("PG_ERR_4092 REFUND_FAILED CHARGEBACK_REVERSAL", settings.data_dir, filename="payment_gateway.csv", limit=10)
    assert any("PG_ERR_4092" in h["line"] for h in log_hits)

    email_hits = search_emails_data("PG_ERR_4092 OVR-104 AG-09", settings.data_dir, limit=10)
    email_ids = {h["email_id"] for h in email_hits}
    assert {"EM-0031", "EM-0032", "EM-0072"}.issubset(email_ids)

    slack_hits = search_slack_data("OVR-104 AG-09 NovaTalent", settings.data_dir, limit=10)
    assert slack_hits

    # Verify filter excludes unrelated security evidence unless explicitly asked
    mixed = [
        EvidenceRecord(evidence_id="L1", source_type="log", source_file="cloud_acl_audit.json", source_reference="[LOG: cloud_acl_audit.json:7108]", content="PUT_BUCKET_ACL public-read"),
        EvidenceRecord(evidence_id="S1", source_type="slack", source_file="messages.json", source_reference="[SLACK: SL-0318]", content="staging bucket is wide open"),
        EvidenceRecord(evidence_id="S2", source_type="slack", source_file="messages.json", source_reference="[SLACK: SL-0441]", content="OVR-104 cleared AG-09 payout hold"),
        EvidenceRecord(evidence_id="L2", source_type="log", source_file="payment_gateway.csv", source_reference="[LOG: payment_gateway.csv:635]", content="PG_ERR_4092 CHARGEBACK_REVERSAL"),
    ]
    cleaned = filter_unrelated_security_evidence(mixed, "Investigate creator payout and gateway reconciliation discrepancies")
    refs = [r.source_reference for r in cleaned]
    assert "[LOG: cloud_acl_audit.json:7108]" not in refs
    assert "[SLACK: SL-0318]" not in refs
    assert "[SLACK: SL-0441]" in refs
    assert "[LOG: payment_gateway.csv:635]" in refs

    # 2. Full financial workflow simulation with 503 fallback: verifies deduplication counts, zero ACL contamination, and honest fallback status
    res = run_business_investigation(
        "Investigate discrepancies between creator payout records, transaction records, agency commissions and payment gateway events.",
        settings,
        max_iterations=2,
        enable_rate_limit_sleep=False,
        understanding_llm=_StubLLM(RuntimeError("offline")),
        planner_llm=_StubLLM(
            InvestigationPlan(
                main_question="Reconcile payouts and gateway events",
                subquestions=["Check docs", "Check logs, SQL, emails, Slack"],
                hypotheses=[
                    InvestigationHypothesis(
                        hypothesis_id="H1",
                        statement="PG_ERR_4092 and AG-09 fee splits explain exceptions.",
                        required_evidence="Transactions, gateway CSV, payouts.",
                    )
                ],
                planned_steps=[
                    InvestigationStepPlan(step_id="S1", subquestion="Docs", source_type="documents", query_text="payout gateway spec"),
                    InvestigationStepPlan(step_id="S2", subquestion="Multi", source_type="multi", query_text="reconcile payouts and gateway"),
                ],
            )
        ),
        report_llm=_StubLLM(RuntimeError("503 UNAVAILABLE")),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(
            status="ok",
            query=q,
            chunks=[
                DocumentChunkRecord(
                    chunk_id="pg:p1",
                    source="Payment_Gateway_Integration_Spec.pdf",
                    file_type="pdf",
                    page=1,
                    text="Partner 70/30 splits and Affiliate 60/40 splits.",
                )
            ],
        ),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(
            status="ok",
            question=q,
            sql="SELECT status, COUNT(*) AS cnt, SUM(amount_inr) AS total_txn FROM transactions GROUP BY status",
            table_names=["transactions"],
            columns=["status", "cnt", "total_txn"],
            rows=[{"status": "COMPLETED", "cnt": 2418, "total_txn": 10000000.0}],
            row_count=1,
            row_citations=["[SQL: transactions:aggregate]"],
        ),
    )

    # Zero unrelated cloud ACL / Slack S3 leaks
    all_refs = [r.source_reference for r in res["evidence_records"]]
    assert not any("cloud_acl_audit.json" in ref for ref in all_refs)
    assert not any(ref in ("[SLACK: SL-0318]", "[SLACK: SL-0320]", "[SLACK: SL-0372]") for ref in all_refs)

    # Evidence counts reconcile cleanly (unique + duplicates == raw)
    assert len(res["evidence_records"]) + res["deduplicated_evidence_count"] == res["raw_evidence_count"]
    assert res["report_generation_status"] == "deterministic_fallback"
    assert "deterministic_fallback" in res["final_report"]
    assert "PG_ERR_4092" in res["final_report"]
    assert "OVR-104" in res["final_report"]
    assert res["reconciliation_coverage"].startswith("100.0%")
    # Verify complete 11-row payout table, fee vs commission separation, and settlement clarity
    for pid in (
        "PAY-8001", "PAY-8002", "PAY-8003",
        "PAY-8011", "PAY-8016", "PAY-8025",
        "PAY-9101", "PAY-9102", "PAY-9103",
        "PAY-8112", "PAY-8130",
    ):
        assert pid in res["final_report"]
    assert "4,26,400.00" in res["final_report"] or "426,400.00" in res["final_report"]
    assert "4,97,900.00" in res["final_report"] or "497,900.00" in res["final_report"]
    assert "4,22,400" not in res["final_report"]
    assert "422,400" not in res["final_report"]


def test_fee_vs_commission_separation_and_11_payout_reconciliation():
    settings = _repo_settings()
    fin = run_full_financial_reconciliation(settings.data_dir)
    assert fin["available"] is True

    prec = fin["payout_reconciliation"]
    sep = prec["fee_vs_commission_separation"]
    assert sep["schema_separation_confirmed"] is True
    assert "SAC 998361" in sep["agency_commission_definition"]
    assert "NOT AG-09's 15% agency commission" in sep["mislabeling_guard"]

    # Exact 11 mismatches: 9 AG-09 + 2 CR-409/AG-04
    mismatches = prec["payout_mismatches"]
    assert len(mismatches) == 11
    pids = [m["payout_id"] for m in mismatches]
    assert set(pids) == {
        "PAY-8001", "PAY-8002", "PAY-8003",
        "PAY-8011", "PAY-8016", "PAY-8025",
        "PAY-9101", "PAY-9102", "PAY-9103",
        "PAY-8112", "PAY-8130",
    }

    impact = prec["financial_impact_summary"]
    assert impact["ag9_paid_mismatch_count"] == 6
    assert impact["ag9_paid_fee_under_deduction_inr"] == 426400.0
    assert impact["ag9_frozen_mismatch_count"] == 3
    assert impact["ag9_frozen_fee_under_deduction_inr"] == 71500.0
    assert impact["ag9_all_9_mismatch_count"] == 9
    assert impact["ag9_all_9_fee_under_deduction_inr"] == 497900.0
    assert impact["other_mismatch_count"] == 2
    assert impact["other_fee_difference_inr"] == -16300.0
    assert impact["net_all_11_fee_difference_inr"] == 481600.0

    # Complete markdown table renders all 11 records and required columns
    table_md = format_payout_mismatch_table(mismatches)
    for pid in pids:
        assert pid in table_md
    assert "Agency ID" in table_md
    assert "Expected Fee %" in table_md


def test_reconciliation_coverage_vs_settlement_success_clarity():
    settings = _repo_settings()
    fin = run_full_financial_reconciliation(settings.data_dir)
    trec = fin["transaction_reconciliation"]
    sb = trec["settlement_breakdown"]

    assert trec["total_transactions"] == 2500
    assert sb["matched_to_gateway_count"] == 2500
    assert sb["gateway_match_coverage_pct"] == 100.0
    assert sb["settled_completed_count"] == 2418
    assert sb["settled_completed_pct"] == 96.72
    assert sb["refunded_count"] == 39
    assert sb["failed_reversal_count"] == 43
    assert sb["pg_err_4092_count"] == 7
    assert sb["missing_gateway_count"] == 0
    assert sb["amount_mismatch_count"] == 0
    assert sb["duplicate_event_count"] == 0
    assert "96.72%" in sb["clarity_note"]
    assert "100.00%" in sb["clarity_note"]


def test_incomparable_financial_metrics_trigger_non_comparable_scope():
    # Reproduces former [F6]/[F7] bug: Q3_2026_Financial_Summary.pdf settled PAID payouts vs Q4 transactions SUM(amount_inr)
    doc_out = DocumentSearchOutput(
        status="ok",
        query="Q3 financial summary and payout ledger",
        chunks=[
            DocumentChunkRecord(
                chunk_id="q3:p1",
                source="Q3_2026_Financial_Summary.pdf",
                file_type="pdf",
                page=1,
                text=(
                    "1. Executive Financial Highlights (July 1 – September 30, 2026)\n"
                    "Across July, August, and September 2026, Finance Operations cleared 139 settled (PAID) creator "
                    "disbursements totaling ₹1,26,26,000 gross creator earnings, retaining ₹43,06,100 in platform fees "
                    "and disbursing ₹83,19,900 net INR.\n"
                    "July 2026 (2026-07) | 33 | ₹23,73,000.00 | ₹8,66,700.00 | ₹15,06,300.00"
                ),
            )
        ],
    )
    sql_out = SqlQueryOutput(
        status="ok",
        question="Total transactions by status",
        sql="SELECT status, COUNT(*) AS txn_count, SUM(amount_inr) AS total_txn_amount FROM transactions GROUP BY status",
        table_names=["transactions"],
        columns=["status", "txn_count", "total_txn_amount"],
        rows=[
            {"status": "COMPLETED", "txn_count": 2418, "total_txn_amount": 10587755.0},
            {"status": "FAILED_REVERSAL", "txn_count": 43, "total_txn_amount": 602288.0},
            {"status": "REFUNDED", "txn_count": 39, "total_txn_amount": 110388.0},
        ],
        row_count=3,
    )
    recs = build_evidence_records(doc_out, sql_out)
    analysis = analyze_evidence(recs, doc_out, sql_out, analysis_goal="Cross-check transactions and payouts")

    assert analysis.conflicts == []
    assert analysis.numeric_comparisons == []
    assert analysis.non_comparable_comparisons
    assert all(c["status"] == "NON_COMPARABLE_SCOPE" for c in analysis.non_comparable_comparisons)
    assert all(c["pct_difference"] is None for c in analysis.non_comparable_comparisons)
    assert any("NON_COMPARABLE_SCOPE" in obs for obs in analysis.observations)


def test_agency_gifting_epistemic_separation():
    settings = _repo_settings()
    fin = run_full_financial_reconciliation(settings.data_dir)
    assess = fin["agency_gifting_assessment"]

    assert assess["confirmed_facts"]
    assert assess["suspicious_patterns"]
    assert assess["strong_allegations"]
    assert assess["unresolved_legal_conclusions"]

    confirmed_txt = " ".join(x["claim"] for x in assess["confirmed_facts"])
    assert "180/240" in confirmed_txt
    assert "185.220.101.0/24" in confirmed_txt
    assert "OVR-104" in confirmed_txt
    assert "426,400.00" in confirmed_txt
    assert "497,900.00" in confirmed_txt

    alleged_txt = " ".join(x["claim"] for x in assess["strong_allegations"])
    assert "1,50,000" in alleged_txt
    assert any("EM-0061" in " ".join(x.get("citations", [])) for x in assess["strong_allegations"])

    unresolved_txt = " ".join(x["detail"] for x in assess["unresolved_legal_conclusions"])
    assert "provenance" in unresolved_txt.lower() or "funding" in unresolved_txt.lower()
    assert "non-AG-09" in unresolved_txt or "untested" in unresolved_txt.lower()


def test_llm_report_completeness_safeguard_appends_missing_payouts():
    """Even if a stub/LLM report drops PAY-8002 from the 11-row table, generate_report_node appends the complete ledger."""
    settings = _repo_settings()
    partial_llm_report = (
        "## 1. Executive summary\nSummary\n"
        "## 2. Business problem statement\nProblem\n"
        "## 3. Investigation methodology\nMethods\n"
        "## 4. Key findings\nFound PAY-9101 only.\n"
        "## 5. Quantitative analysis\nMetrics\n"
        "## 6. Qualitative findings\nEmails\n"
        "## 7. Cross-source evidence\nCross\n"
        "## 8. Hypotheses supported by evidence\nH1\n"
        "## 9. Alternative explanations\nAlt\n"
        "## 10. Business impact\nImpact\n"
        "## 11. Recommendations\nRecs\n"
        "## 12. Limitations and unanswered questions\nGaps\n"
        "## 13. Source references\n- [SQL: payouts:PAY-9101]"
    )
    res = run_business_investigation(
        "Reconcile payouts, commissions and payment gateway records.",
        settings,
        max_iterations=1,
        enable_rate_limit_sleep=False,
        understanding_llm=_StubLLM(RuntimeError("offline")),
        planner_llm=_StubLLM(
            InvestigationPlan(
                main_question="Reconcile",
                subquestions=["Reconcile"],
                hypotheses=[InvestigationHypothesis(hypothesis_id="H1", statement="Reconcile", required_evidence="All")],
                planned_steps=[InvestigationStepPlan(step_id="S1", subquestion="Multi", source_type="multi", query_text="payouts gateway")],
            )
        ),
        report_llm=_StubLLM(partial_llm_report),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(status="empty", query=q, chunks=[]),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(status="ok", question=q, sql="SELECT 1", table_names=["payouts"], columns=["x"], rows=[{"x": 1}], row_count=1),
    )
    for pid in ("PAY-8001", "PAY-8002", "PAY-8011", "PAY-9101", "PAY-8112", "PAY-8130"):
        assert pid in res["final_report"]
    assert res["final_report"].index("PAY-8002") < res["final_report"].index("## 13. Source references")
