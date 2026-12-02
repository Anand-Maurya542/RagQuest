from __future__ import annotations

import sqlite3
from pathlib import Path

from src.config import Settings
from src.data_discovery import discover_available_data
from src.dmca_enforcement_analysis import (
    analyze_dmca_and_enforcement,
    dmca_sql_dimension_to_output,
    filter_irrelevant_dmca_evidence,
    inspect_dmca_sqlite_schema,
    is_dmca_enforcement_investigation_query,
    run_focused_dmca_sql_dimensions,
)
from src.fraud_investigation import is_fraud_override_investigation_query
from src.investigation_graph import run_business_investigation
from src.orchestrator_schemas import DocumentChunkRecord, DocumentSearchOutput, EvidenceRecord


SCENARIO_4_PROBLEM = (
    "Identify potentially coordinated creator activity, suspicious virtual gifting patterns, payout manipulation "
    "and abuse of internal fraud overrides. Determine the relationships between creators, agencies, viewer accounts, "
    "payment events and internal employees."
)

SCENARIO_5_PROBLEM = (
    "Investigate whether creator account suspensions, copyright strikes, or Trust & Safety enforcement actions "
    "affected MWI's streaming reliability, creator monetization, payout distributions and business operations."
)


def _settings_for_repo(tmp_path: Path | None = None) -> Settings:
    repo_root = Path(__file__).resolve().parents[1]
    root = tmp_path if tmp_path is not None else (repo_root / "data")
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
        data_dir=root,
        documents_dir=root / "documents",
        structured_dir=root / "structured",
    )


def _mock_dmca_sql(_q: str, settings: Settings):
    return dmca_sql_dimension_to_output(settings.data_dir / "database" / "mwi_enterprise.db")


class _Raise503Llm:
    def with_structured_output(self, _schema):
        return self

    def invoke(self, _messages):
        raise RuntimeError("503 UNAVAILABLE. Model experiencing high demand.")


def _mock_dmca_docs(query: str, _settings, vector_store=None) -> DocumentSearchOutput:
    return DocumentSearchOutput(
        status="ok",
        query=query,
        chunks=[
            DocumentChunkRecord(
                chunk_id="sop:c1",
                source="Copyright_and_DMCA_Compliance_SOP.pdf",
                file_type="pdf",
                page=2,
                chunk_index=1,
                score=0.95,
                text="SOP-LGL-012: Intake Triage within 2 Hours; Content Disablement within 4 Hours; 3 active strikes within 90 days trigger automatic 7-day suspension.",
            ),
            DocumentChunkRecord(
                chunk_id="cg:c1",
                source="Community_Guidelines_and_Transparency_Report.pdf",
                file_type="pdf",
                page=2,
                chunk_index=1,
                score=0.94,
                text="POL-COM-011: Strictly prohibits unannounced algorithmic discovery attenuation or retaliatory setting of discovery_throttle_flag=1 without creator notice.",
            ),
        ],
    )


def test_clean_investigation_state_and_scenario4_to_scenario5_isolation():
    assert is_dmca_enforcement_investigation_query(SCENARIO_5_PROBLEM) is True
    assert is_fraud_override_investigation_query(SCENARIO_5_PROBLEM) is False
    assert is_fraud_override_investigation_query(SCENARIO_4_PROBLEM) is True
    assert is_dmca_enforcement_investigation_query(SCENARIO_4_PROBLEM) is False

    settings = _settings_for_repo()
    failing = _Raise503Llm()

    res4 = run_business_investigation(
        SCENARIO_4_PROBLEM,
        settings,
        max_iterations=2,
        enable_rate_limit_sleep=False,
        understanding_llm=failing,
        planner_llm=failing,
        report_llm=failing,
        document_tool_fn=_mock_dmca_docs,
        sql_tool_fn=lambda q, s: {"status": "ok", "question": q, "sql": "SELECT 1", "table_names": ["creators"], "columns": ["creator_id"], "rows": [{"creator_id": "CR-601"}], "row_count": 1, "truncated": False, "supporting_summary": "CR-601"},
    )
    res5 = run_business_investigation(
        SCENARIO_5_PROBLEM,
        settings,
        max_iterations=2,
        enable_rate_limit_sleep=False,
        understanding_llm=failing,
        planner_llm=failing,
        report_llm=failing,
        document_tool_fn=_mock_dmca_docs,
        sql_tool_fn=_mock_dmca_sql,
    )

    assert res4["investigation_id"] != res5["investigation_id"]
    assert res4["fraud_summary"] is not None and res4["fraud_summary"].get("available") is True
    assert res5.get("fraud_summary") is None
    assert res5.get("dmca_summary") is not None and res5["dmca_summary"].get("available") is True

    rep5 = res5["final_report"]
    for leaked in ("AG-09", "NovaTalent", "OVR-104", "185.220.101.0/24", "1,50,000", "VWR-90"):
        assert leaked not in rep5, f"Scenario 4 contamination leaked into Scenario 5 report: {leaked}"
    for expected in ("CR-512", "CR-715", "STR-022", "EMP-054", "discovery_throttle_flag"):
        assert expected in rep5


def test_gemini_planner_503_fallback_uses_domain_queries_and_records_mode():
    settings = _settings_for_repo()
    failing = _Raise503Llm()

    def _discovery_with_docs(understanding, s):
        d = discover_available_data(understanding, s)
        return d.model_copy(update={"document_count": 30, "chunk_count": 278})

    res = run_business_investigation(
        SCENARIO_5_PROBLEM,
        settings,
        max_iterations=5,
        enable_rate_limit_sleep=False,
        understanding_llm=failing,
        planner_llm=failing,
        report_llm=failing,
        discovery_fn=_discovery_with_docs,
        document_tool_fn=_mock_dmca_docs,
        sql_tool_fn=_mock_dmca_sql,
    )

    assert res["planner_mode"] == "deterministic_fallback"
    assert res["plan"] is not None
    steps = res["plan"].planned_steps
    assert len(steps) == 5
    # Planner fallback must NOT simply repeat the raw prompt across every tool
    assert all(st.query_text.strip() != SCENARIO_5_PROBLEM.strip() for st in steps)
    assert len({st.query_text for st in steps}) == 5
    # Initial H1..H5 hypotheses created and evaluated independently
    hyps = {h.hypothesis_id: h for h in res["plan"].hypotheses}
    assert set(hyps.keys()) == {"H1", "H2", "H3", "H4", "H5"}
    assert hyps["H4"].status == "confirmed"
    assert hyps["H1"].status == "supported"
    assert hyps["H5"].status == "inconclusive"


def test_dmca_specific_sql_joins_on_creator_id_and_no_100_row_truncation():
    repo_root = Path(__file__).resolve().parents[1]
    db_path = repo_root / "data" / "database" / "mwi_enterprise.db"

    schema = inspect_dmca_sqlite_schema(db_path)
    assert schema["available"] is True
    assert set(schema["dmca_strikes_columns"]) == {
        "strike_id", "creator_id", "claimant", "content_reference", "issued_at", "status"
    }
    assert "notice_timestamp" in schema["missing_from_dmca_strikes_table"]
    assert "authorizing_employee" in schema["missing_from_dmca_strikes_table"]

    dims = run_focused_dmca_sql_dimensions(db_path, max_rows=100)
    assert len(dims) == 5
    for d in dims:
        assert d["truncated"] is False, f"Focused dimension truncated unexpectedly: {d['dimension']}"
        assert "AG-09" not in d["sql"]
    assert dims[0]["row_count"] == 25  # all dmca_strikes joined on creator_id
    assert dims[1]["row_count"] >= 20  # throttled/multi-strike channels


def test_suspension_timeline_rtmp_correlation_and_monetization_windows():
    repo_root = Path(__file__).resolve().parents[1]
    res = analyze_dmca_and_enforcement(repo_root / "data")
    assert res["available"] is True

    # Suspension SLA & reconstruction for CR-512
    ds = res["dmca_strikes_summary"]
    assert ds["total_strikes"] == 25
    sla = ds["str022_sla_check"]
    assert sla["notice_utc"] == "2026-10-22T11:15:00Z"
    assert sla["validated_utc"] == "2026-10-22T13:10:00Z"
    assert sla["disabled_and_suspended_utc"] == "2026-10-22T15:00:00Z"
    assert sla["intake_sla_minutes"] == 115
    assert sla["triage_lag_minutes"] == 115
    assert sla["triage_sla_target_minutes"] == 120
    assert sla["validation_to_disablement_sla_minutes"] == 110
    assert sla["disablement_sla_target_minutes"] == 240
    assert sla["total_notice_to_suspension_minutes"] == 225
    assert sla["compliant"] is True

    # RTMP impact separation: 0 events during CR-512 suspension; OOM events separated cleanly
    rtmp = res["rtmp_impact_analysis"]
    assert rtmp["cr512_window"]["events_during_suspension"] == []
    assert rtmp["cr512_window"]["first_event_after"]["timestamp_utc"] == "2026-10-30T03:39:00Z"
    assert len(rtmp["cr715_window"]["events_during_throttle"]) >= 1
    assert any("ERR_DROP_CONN" in x["line"] for x in rtmp["cr512_window"]["unrelated_infra_events_separated"])

    # Monetization pre/during/post comparison
    cr512_tx = res["monetization_impact_analysis"]["cr512_transactions_windows"]
    assert cr512_tx["before"]["completed_gross_inr"] == 37499.0
    assert cr512_tx["during"]["completed_gross_inr"] == 0.0
    assert cr512_tx["after"]["completed_gross_inr"] == 52499.0
    assert any(p["payout_id"] == "PAY-8014" and p["status"] == "FROZEN" for p in res["monetization_impact_analysis"]["cr512_payouts"])

    # CR-715 retaliatory throttling & denied SQL DELETE
    cr_res = res["channel_restrictions_summary"]
    assert cr_res["discovery_throttled_count"] == 14
    assert cr_res["discovery_throttled_by_employee"] == {"EMP-119": 8, "EMP-054": 6}
    assert res["manual_overrides_vs_enforcement"]["cr512_fraud_overrides"] == []
    assert res["manual_overrides_vs_enforcement"]["denied_history_delete"]["action"] == "SQL_EXEC"


def test_missing_dmca_records_and_unsupported_causation_guard(tmp_path: Path):
    # Build empty SQLite DB missing DMCA records
    db_dir = tmp_path / "database"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "mwi_enterprise.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE creators (creator_id TEXT PRIMARY KEY, handle TEXT, tier TEXT, watch_hours_q3 INTEGER, kyc_status TEXT, agency_id TEXT, ad_split_pct INTEGER)")
    conn.execute("CREATE TABLE dmca_strikes (strike_id TEXT PRIMARY KEY, creator_id TEXT, claimant TEXT, content_reference TEXT, issued_at TEXT, status TEXT)")
    conn.execute("CREATE TABLE channel_status (creator_id TEXT PRIMARY KEY, is_live INTEGER, strike_count INTEGER, discovery_throttle_flag INTEGER, updated_by TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE employees (emp_id TEXT PRIMARY KEY, name TEXT, role TEXT, department TEXT, email TEXT, manager_id TEXT, workstation_ip TEXT)")
    conn.execute("CREATE TABLE role_permissions (perm_id TEXT PRIMARY KEY, emp_id TEXT, permission_scope TEXT, granted_at TEXT, revoked_at TEXT)")
    conn.execute("CREATE TABLE fraud_overrides (override_id TEXT PRIMARY KEY, creator_id TEXT, analyst_id TEXT, reason TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE payouts (payout_id TEXT PRIMARY KEY, creator_id TEXT, gross_inr REAL, platform_fee_inr REAL, net_inr REAL, status TEXT, approved_by TEXT, paid_at TEXT)")
    conn.execute("CREATE TABLE transactions (txn_id TEXT PRIMARY KEY, viewer_id TEXT, creator_id TEXT, item_type TEXT, amount_inr REAL, status TEXT, created_at TEXT)")
    conn.commit()
    conn.close()

    res = analyze_dmca_and_enforcement(tmp_path)
    assert res["available"] is True
    assert res["dmca_strikes_summary"]["total_strikes"] == 0
    assert res["channel_restrictions_summary"]["discovery_throttled_count"] == 0

    # Relevance filter blocks unrelated AG-09 / ACL contamination cleanly
    contaminated = [
        EvidenceRecord(evidence_id="E1", source_type="email", source_file="emails.json", source_name="EM-0061", source_reference="[EMAIL: EM-0061]", content="NovaTalent AG-09 OVR-104 ₹1,50,000 referral fee"),
        EvidenceRecord(evidence_id="E2", source_type="email", source_file="emails.json", source_name="EM-0018", source_reference="[EMAIL: EM-0018]", content="FORMAL DMCA TAKEDOWN NOTICE CR-512 VortexPlays STR-022"),
    ]
    filtered = filter_irrelevant_dmca_evidence(contaminated, SCENARIO_5_PROBLEM)
    assert [r.evidence_id for r in filtered] == ["E2"]

    # Unsupported causation guard: question 7 reports temporal association + INCONCLUSIVE schema/ad limits
    settings = _settings_for_repo()
    failing = _Raise503Llm()
    full_res = run_business_investigation(
        SCENARIO_5_PROBLEM,
        settings,
        max_iterations=2,
        enable_rate_limit_sleep=False,
        understanding_llm=failing,
        planner_llm=failing,
        report_llm=failing,
        document_tool_fn=_mock_dmca_docs,
        sql_tool_fn=_mock_dmca_sql,
    )
    q7 = next(q for q in full_res["question_answers"] if q.question_number == 7)
    assert q7.classification == "SUPPORTED_HYPOTHESIS"
    assert "2026-10-01" in q7.answer
    assert any(f.evidence_classification == "POLICY_ONLY" for f in full_res["verified_findings"])


def test_dmca_sla_boundary_math_and_finding_wording():
    settings = _settings_for_repo()
    failing = _Raise503Llm()
    full_res = run_business_investigation(
        SCENARIO_5_PROBLEM,
        settings,
        max_iterations=5,
        enable_rate_limit_sleep=False,
        understanding_llm=failing,
        planner_llm=failing,
        report_llm=failing,
        document_tool_fn=_mock_dmca_docs,
        sql_tool_fn=_mock_dmca_sql,
    )
    sla = full_res["dmca_summary"]["dmca_strikes_summary"]["str022_sla_check"]
    assert sla["intake_sla_minutes"] == 115
    assert sla["validation_to_disablement_sla_minutes"] == 110
    assert sla["total_notice_to_suspension_minutes"] == 225
    report = full_res["final_report"]
    assert "115" in report and "110" in report and "225" in report
    assert "225 min <= 240 min disablement" not in report
    assert "disablement=225m" not in report
    q3 = next(q for q in full_res["question_answers"] if q.question_number == 3)
    assert "intake_sla_minutes = 115 min" in q3.answer
    assert "validation_to_disablement_sla_minutes = 110 min" in q3.answer
    assert "total_notice_to_suspension_minutes = 225 min" in q3.answer


def test_scenario5_finding_isolation_blocks_residual_scenario4_while_preserving_emp119_mod_write():
    from src.orchestrator_schemas import SqlQueryOutput

    settings = _settings_for_repo()
    failing = _Raise503Llm()
    call_idx = {"n": 0}

    def _mixed_sql(q: str, s: Settings) -> SqlQueryOutput:
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return SqlQueryOutput(
                status="ok",
                question=q,
                sql="SELECT emp_id, perm_id, creator_id, payout_id FROM role_permissions JOIN payouts WHERE perm_id='PERM-0013'",
                table_names=["role_permissions", "payouts"],
                row_count=2,
                row_citations=["PERM-0013", "CR-409", "PAY-8112"],
                rows_preview=[
                    {"emp_id": "EMP-119", "perm_id": "PERM-0013", "permission_scope": "fraud-override", "creator_id": "CR-409", "payout_id": "PAY-8112"},
                ],
                supporting_summary="EMP-119 PERM-0013 fraud-override and CR-409 payout PAY-8112 review.",
            )
        return dmca_sql_dimension_to_output(s.data_dir / "database" / "mwi_enterprise.db")

    full_res = run_business_investigation(
        SCENARIO_5_PROBLEM,
        settings,
        max_iterations=5,
        enable_rate_limit_sleep=False,
        understanding_llm=failing,
        planner_llm=failing,
        report_llm=failing,
        document_tool_fn=_mock_dmca_docs,
        sql_tool_fn=_mixed_sql,
    )
    findings_text = "\n".join(f"{f.finding_id} {f.claim} {f.source_reference}" for f in full_res["verified_findings"])
    for leaked in ("CR-409", "PAY-8112", "PERM-0013", "fraud-override", "AG-09", "OVR-104", "NovaTalent"):
        assert leaked not in findings_text, f"Residual Scenario 4 leak in findings: {leaked}"
        assert leaked not in full_res["final_report"], f"Residual Scenario 4 leak in final_report: {leaked}"

    # Genuinely relevant EMP-119 moderation activity stays intact
    assert full_res["dmca_summary"]["channel_restrictions_summary"]["discovery_throttled_by_employee"]["EMP-119"] == 8
    assert "PERM-0012" in full_res["final_report"] or "EMP-119" in full_res["final_report"]


def test_evidence_count_reconciliation_and_finding_classification_counts():
    settings = _settings_for_repo()
    failing = _Raise503Llm()

    def _discovery_with_docs(understanding, s):
        d = discover_available_data(understanding, s)
        return d.model_copy(update={"document_count": 30, "chunk_count": 278})

    full_res = run_business_investigation(
        SCENARIO_5_PROBLEM,
        settings,
        max_iterations=5,
        enable_rate_limit_sleep=False,
        understanding_llm=failing,
        planner_llm=failing,
        report_llm=failing,
        discovery_fn=_discovery_with_docs,
        document_tool_fn=_mock_dmca_docs,
        sql_tool_fn=_mock_dmca_sql,
    )
    ev = full_res["evidence_counts"]
    assert ev["tool_evidence_records"] + ev["analyzer_evidence_records"] == ev["raw_evidence_records"]
    assert ev["raw_evidence_records"] - ev["deduplicated_evidence_records"] == ev["unique_evidence_records"]
    assert ev["unique_evidence_records"] == len(full_res["evidence_records"])
    assert ev["raw_source_results"] == sum(s.result_count for s in full_res["source_execution"])
    assert ev["analyzer_evidence_records"] > 0

    cls_counts = full_res["finding_classification_counts"]
    expected_keys = {
        "CONFIRMED_FACT",
        "SUPPORTED_HYPOTHESIS",
        "ANOMALY_DETECTED",
        "POLICY_ONLY",
        "INCONCLUSIVE",
        "NOT_SUPPORTED",
    }
    assert set(cls_counts.keys()) == expected_keys
    assert sum(cls_counts.values()) == len(full_res["verified_findings"])
    assert cls_counts["CONFIRMED_FACT"] >= 4
    assert cls_counts["POLICY_ONLY"] >= 1
