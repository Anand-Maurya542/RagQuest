from __future__ import annotations

from pathlib import Path

from src.config import Settings
from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.fraud_investigation import (
    filter_irrelevant_fraud_evidence,
    is_fraud_override_investigation_query,
    run_creator_fraud_investigation,
    score_fraud_evidence_relevance,
)
from src.financial_reconciliation import is_financial_investigation_query
from src.investigation_graph import run_business_investigation
from src.investigation_schemas import (
    InvestigationHypothesis,
    InvestigationPlan,
    InvestigationStepPlan,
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
    def __init__(self, value):
        self.value = value

    def invoke(self, _messages):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

    def with_structured_output(self, _schema):
        return self


def test_revenue_stream_aware_fee_calculation_and_financial_impact():
    settings = _repo_settings()
    fraud = run_creator_fraud_investigation(settings.data_dir)
    assert fraud["available"] is True

    rp = fraud["revenue_stream_payout_reconciliation"]
    # PAY-9101..9103 reconcile cleanly to 100% SUPER_CROWN (10% fee under POL-MON-004 -> 0 fee-rate discrepancy)
    assert set(rp["confirmed_super_crown_fee_matches"]) == {"PAY-9101", "PAY-9102", "PAY-9103"}
    for row in rp["rows"]:
        if row["payout_id"] in ("PAY-9101", "PAY-9102", "PAY-9103"):
            assert row["expected_fee_pct_reconstructed"] == 10.0
            assert row["fee_difference_reconstructed"] == 0.0
            assert row["classification"] == "CONFIRMED_FACT"

    # Pre-Oct-1 PAID (PAY-8001..8003) and FROZEN (PAY-8011/16/25) cannot be uniquely reconstructed -> INCONCLUSIVE
    for pid in ("PAY-8001", "PAY-8002", "PAY-8003", "PAY-8011", "PAY-8016", "PAY-8025"):
        assert pid in rp["provisional_inconclusive_payouts"]

    # Financial impact strictly separates paid disbursed vs frozen escrow vs recovered vs commission
    fi = fraud["financial_impact_breakdown"]
    assert fi["paid_ag9_suspected_ring_payouts"]["net_disbursed_inr"] == 1336500.0
    assert fi["frozen_payout_exposure_not_realized_loss"]["net_held_in_escrow_inr"] == 256500.0
    assert "NOT a realized loss" in fi["frozen_payout_exposure_not_realized_loss"]["note"]
    assert fi["actual_recovered_inr"] == 0.0
    assert fi["potential_recoverable_ceiling_inr"] == 1336500.0
    assert "SAC 998361" in fi["agency_commission_separation"]


def test_viewer_cluster_cgnat_baseline_and_missing_provenance():
    settings = _repo_settings()
    fraud = run_creator_fraud_investigation(settings.data_dir)
    va = fraud["viewer_cluster_analysis"]

    assert va["clustered_subnet"] == "185.220.101.0/24"
    assert va["clustered_event_count"] == 180
    assert va["clustered_unique_viewers"] == 44
    assert va["clustered_total_inr"] == 1485000.0
    assert va["multi_creator_viewer_count"] > 0
    assert "UNAVAILABLE" in va["device_and_funding_provenance_status"]
    assert "ANOMALY_DETECTED" in va["epistemic_note"]

    # Non-AG-09 CGNAT/tournament creators show distributed consumer ISP baselines (<10% top subnet)
    by_cr = {b["creator_id"]: b for b in va["cgnat_vs_cluster_baseline"]}
    assert by_cr["CR-144"]["top_subnet_share_pct"] < 10.0
    assert "CGNAT" in by_cr["CR-144"]["pattern_interpretation"]
    assert by_cr["CR-112"]["top_subnet_share_pct"] < 10.0
    assert by_cr["CR-601"]["top_subnet_share_pct"] == 75.0


def test_override_authorization_validation_for_all_10_emp119_records():
    settings = _repo_settings()
    fraud = run_creator_fraud_investigation(settings.data_dir)
    oa = fraud["employee_override_audit"]

    assert oa["total_overrides_in_db"] == 15
    assert oa["emp119_override_count"] == 10
    rows = {r["override_id"]: r for r in oa["audited_emp119_overrides"]}
    assert set(rows) == {
        "OVR-102", "OVR-104", "OVR-106", "OVR-107", "OVR-109",
        "OVR-110", "OVR-111", "OVR-113", "OVR-114", "OVR-115",
    }

    # OVR-104 violated POL-TNS-006 despite active PERM-0013; other verified CGNAT/tournament overrides did not auto-violate
    assert rows["OVR-104"]["policy_compliance_status"].startswith("NON_COMPLIANT")
    assert rows["OVR-104"]["classification"] == "SUPPORTED_HYPOTHESIS"
    assert rows["OVR-102"]["policy_compliance_status"].startswith("RBAC_AUTHORIZED_CONSISTENT")
    assert rows["OVR-102"]["classification"] == "CONFIRMED_FACT"
    # Un-disbursed PENDING/REJECTED KYC creators had zero payouts released
    assert "NO_PAYOUT_RELEASED" in rows["OVR-110"]["policy_compliance_status"]
    assert rows["OVR-110"]["payouts_after"] == ["None"]


def test_allegation_vs_verified_payment_epistemic_separation():
    settings = _repo_settings()
    fraud = run_creator_fraud_investigation(settings.data_dir)
    ep = fraud["epistemic_classifications"]

    assert any("180/240" in s for s in ep["CONFIRMED_FACT"])
    assert any("185.220.101.0/24" in s for s in ep["ANOMALY_DETECTED"])
    assert any("NT-CON-2026-1116" in s for s in ep["SUPPORTED_HYPOTHESIS"])
    assert any("bank-statement execution" in s.lower() or "bank verification" in s.lower() for s in ep["INCONCLUSIVE"])
    assert any("SUPER_CROWN" in s for s in ep["NOT_SUPPORTED"])
    assert any("all 10 EMP-119 overrides" in s for s in ep["NOT_SUPPORTED"])


def test_cross_investigation_contamination_relevance_and_non_comparable_subscription_tiers():
    scenario4_q = (
        "Identify potentially coordinated creator activity, suspicious virtual gifting patterns, "
        "payout manipulation and abuse of internal fraud overrides."
    )
    scenario2_q = "Reconcile creator payouts, transactions, and payment gateway settlement events including PG_ERR_4092."
    assert is_fraud_override_investigation_query(scenario4_q) is True
    assert is_fraud_override_investigation_query(scenario2_q) is False
    assert is_financial_investigation_query(scenario2_q) is True

    # Relevance scoring & filtering excludes CR-101/Indus Digital, PG_ERR_4092, PRJ-08 sentiment, and cloud ACL noise
    mixed = [
        EvidenceRecord(evidence_id="N1", source_type="sql", source_file="mwi_enterprise.db", source_reference="[SQL: creators:CR-101]", content="CR-101 (OrionBlade) Indus Digital Media payouts"),
        EvidenceRecord(evidence_id="N2", source_type="log", source_file="payment_gateway.csv", source_reference="[LOG: payment_gateway.csv:635]", content="TXN-00159 CHARGEBACK_REVERSAL FAILED PG_ERR_4092"),
        EvidenceRecord(evidence_id="N3", source_type="email", source_file="emails.json", source_reference="[EMAIL: EM-0089]", content="PRJ-08 Chat Moderation Sentiment Classifier v2"),
        EvidenceRecord(evidence_id="K1", source_type="sql", source_file="mwi_enterprise.db", source_reference="[SQL: fraud_overrides:OVR-104]", content="OVR-104 cleared CR-601 by EMP-119"),
        EvidenceRecord(evidence_id="K2", source_type="email", source_file="emails.json", source_reference="[EMAIL: EM-0061]", content="rajiv@novatalent.in AG-09 1,50,000 referral fee EMP-119"),
    ]
    assert score_fraud_evidence_relevance(mixed[0], scenario4_q) < 0.25
    assert score_fraud_evidence_relevance(mixed[1], scenario4_q) < 0.25
    assert score_fraud_evidence_relevance(mixed[2], scenario4_q) < 0.25
    kept = filter_irrelevant_fraud_evidence(mixed, problem=scenario4_q)
    assert [r.evidence_id for r in kept] == ["K1", "K2"]

    # Subscription unit tier prices (₹ 499/mo, ₹ 1,499/mo) NEVER produce % diffs against SQL net_inr
    doc_out = DocumentSearchOutput(
        status="ok",
        query="virtual currency tiers and payouts",
        chunks=[
            DocumentChunkRecord(
                chunk_id="vc:p2",
                source="Virtual_Currency_Economy_Design.pdf",
                file_type="pdf",
                page=2,
                text=(
                    "4. Channel Subscriptions (SUBSCRIPTION)\n"
                    "Viewers may subscribe monthly to Partner and Affiliate channels at Tier 1 (₹ 199/mo), "
                    "Tier 2 (₹ 499/mo), or Tier 3 (₹ 1,499/mo). Net subscription proceeds combine with ad-revenue share."
                ),
            )
        ],
    )
    sql_out = SqlQueryOutput(
        status="ok",
        question="Creator payouts net",
        sql="SELECT payout_id, net_inr FROM payouts",
        table_names=["payouts"],
        columns=["payout_id", "net_inr"],
        rows=[{"payout_id": "PAY-9101", "net_inr": 720000.0}, {"payout_id": "PAY-9102", "net_inr": 346500.0}],
        row_count=2,
    )
    recs = build_evidence_records(doc_out, sql_out)
    ea = analyze_evidence(recs, doc_out, sql_out, analysis_goal="Check payouts")
    assert ea.conflicts == []
    assert ea.numeric_comparisons == []
    assert any(c["status"] == "NON_COMPARABLE_SCOPE" for c in ea.non_comparable_comparisons)


def test_scenario4_end_to_end_isolation_and_risk_based_fallback_report():
    settings = _repo_settings()
    res = run_business_investigation(
        "Identify potentially coordinated creator activity, suspicious virtual gifting patterns, payout manipulation and abuse of internal fraud overrides.",
        settings,
        max_iterations=2,
        enable_rate_limit_sleep=False,
        understanding_llm=_StubLLM(RuntimeError("offline")),
        planner_llm=_StubLLM(
            InvestigationPlan(
                main_question="Audit creator fraud, gifting patterns, and override abuse",
                subquestions=["Audit overrides and payouts", "Audit viewer clustering and comms"],
                hypotheses=[
                    InvestigationHypothesis(
                        hypothesis_id="H1",
                        statement="AG-09 gifting cluster and OVR-104 reflect potentially coordinated override abuse.",
                        required_evidence="fraud_overrides, gifting_events.csv, emails",
                    ),
                    InvestigationHypothesis(
                        hypothesis_id="H2",
                        statement="AG-09 gifting burst was a legitimate promotional campaign CGNAT false positive.",
                        required_evidence="sponsor brief and distributed ISP IPs",
                    ),
                ],
                planned_steps=[
                    InvestigationStepPlan(step_id="S1", subquestion="Docs", source_type="documents", query_text="anti fraud override policy CGNAT"),
                    InvestigationStepPlan(step_id="S2", subquestion="Multi", source_type="multi", query_text="AG-09 OVR-104 EMP-119 185.220.101"),
                ],
            )
        ),
        report_llm=_StubLLM(RuntimeError("503 UNAVAILABLE")),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(status="empty", query=q, chunks=[]),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(
            status="ok",
            question=q,
            sql="SELECT creator_id, handle FROM creators WHERE agency_id = 'AG-09'",
            table_names=["creators"],
            columns=["creator_id", "handle"],
            rows=[{"creator_id": "CR-601", "handle": "ShadowGamer99"}],
            row_count=1,
            row_citations=["[SQL: creators:CR-601]"],
        ),
    )

    assert res.get("fraud_summary") and res["fraud_summary"]["available"] is True
    assert res.get("financial_summary") is None
    # Zero Scenario 2 PG_ERR_4092 leakage
    assert "PG_ERR_4092" not in res["final_report"]
    # Risk-based recommendation (no blind termination) & all 10 EMP-119 overrides covered
    assert "temporary" in res["final_report"].lower() or "risk-based" in res["final_report"].lower()
    assert "OVR-115" in res["final_report"]
    assert "PERM-0013" in res["final_report"]
    hyps = {h.hypothesis_id: h for h in res["plan"].hypotheses}
    assert hyps["H1"].status == "supported"
    assert hyps["H2"].status == "not_supported"
