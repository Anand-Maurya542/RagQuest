from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.comms_logs import search_logs_data
from src.config import Settings
from src.investigation_graph import run_business_investigation
from src.investigation_schemas import (
    DataDiscoverySummary,
    InvestigationHypothesis,
    InvestigationPlan,
    InvestigationStepPlan,
    ProblemUnderstanding,
)
from src.orchestrator_schemas import DocumentChunkRecord, DocumentSearchOutput, EvidenceRecord, SqlQueryOutput
from src.security_analysis import (
    analyze_cloud_acl_logs,
    build_security_question_answers,
    classify_security_event,
    compute_completion_status,
    compute_source_execution_summary,
)
from src.sql_qa import answer_sql_question, parse_sql_generation_json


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


def test_security_event_classification_distinguishes_denied_internal_acl_iam_external():
    # 1. GET_OBJECT + DENIED -> never external exposure
    assert (
        classify_security_event(
            "GET_OBJECT", "DENIED", "10.40.12.20", "s3://mwi-dmca-evidence-vault/chunk.ts", "IAM policy denied"
        )
        == "denied_access"
    )
    # 2. Authorized internal PUT_OBJECT + SUCCESS -> authorized_write, NOT PII/SDK exposure
    assert (
        classify_security_event(
            "PUT_OBJECT", "SUCCESS", "10.40.12.16", "s3://mwi-terraform-state-prod/manifests/index_v4.m3u8", "Authorized PUT_OBJECT"
        )
        == "authorized_write"
    )
    # 3. Internal GET_OBJECT + SUCCESS -> internal_authorized_access
    assert (
        classify_security_event(
            "GET_OBJECT", "SUCCESS", "10.42.4.15", "s3://mwi-terraform-state-prod/daily_metrics.parquet", "Authorized"
        )
        == "internal_authorized_access"
    )
    # 4. PUT_BUCKET_ACL public-read vs private
    assert (
        classify_security_event(
            "PUT_BUCKET_ACL", "SUCCESS", "10.42.8.87", "s3://mwi-staging-webrtc-sdk-01", "ACL changed from private to public-read"
        )
        == "acl_public_exposure"
    )
    assert (
        classify_security_event(
            "PUT_BUCKET_ACL", "SUCCESS", "10.42.4.15", "s3://mwi-staging-webrtc-sdk-01", "ACL restored to private"
        )
        == "acl_remediation"
    )
    # 5. IAM policy / role assumption events
    assert (
        classify_security_event("ASSUME_ROLE", "SUCCESS", "10.42.8.87", "s3://mwi-vod-archive-bom-01", "Authorized ASSUME_ROLE")
        == "iam_policy_change"
    )
    # 6. External GET_OBJECT + SUCCESS -> confirmed external exposure
    assert (
        classify_security_event(
            "GET_OBJECT", "SUCCESS", "198.51.100.77", "s3://mwi-staging-webrtc-sdk-01/payout_ledger_q3_2026.csv", "Anonymous external HTTP GET"
        )
        == "external_successful_access"
    )


def test_acl_analyzer_and_targeted_log_search_discover_exact_bucket_objects_and_external_ip():
    settings = _repo_settings()
    summary = analyze_cloud_acl_logs(settings.data_dir, lead_buckets=["mwi-staging-webrtc-sdk-01"])

    assert summary["available"] is True
    assert "mwi-staging-webrtc-sdk-01" in summary["exposed_buckets"]
    assert "198.51.100.77" in summary["external_ips"]
    assert len(summary["external_accesses"]) == 45
    assert "s3://mwi-staging-webrtc-sdk-01/webrtc_sdk_v3_internal.tar.gz" in summary["accessed_objects"]
    assert "s3://mwi-staging-webrtc-sdk-01/payout_ledger_q3_2026.csv" in summary["accessed_objects"]
    assert summary["counts_by_category"]["denied_access"] > 0
    assert "INC-2026-019" in summary["related_incidents"]

    # Targeted search ranks PUT_BUCKET_ACL and external GET hits cleanly preserving line numbers
    hits = search_logs_data("mwi-staging-webrtc-sdk-01 PUT_BUCKET_ACL public-read", settings.data_dir, filename="cloud_acl_audit.json", limit=5)
    assert hits
    assert any(h["line_number"] == 7108 for h in hits)
    assert any(h["citation"] == "[LOG: cloud_acl_audit.json:7108]" for h in hits)


def test_sql_json_parsing_handles_raw_control_newlines_and_rejects_broken_json():
    # Gemini sometimes puts literal raw newlines inside JSON strings (caused "Invalid control character" error)
    raw_with_control_newline = '{\n  "can_answer": true,\n  "sql": "SELECT incident_id,\nseverity FROM incidents LIMIT 5",\n  "reason": "Query incidents"\n}'
    parsed = parse_sql_generation_json(raw_with_control_newline)
    assert parsed["can_answer"] is True
    assert "SELECT incident_id" in parsed["sql"]

    # Invalid JSON fails cleanly via answer_sql_question without crashing
    settings = _repo_settings()
    res = answer_sql_question(
        "List incidents",
        settings,
        schema_tables=[],
    )
    assert res.schema_empty is True

    bad_llm = _StubLLM("not json at all {broken")
    from src.models import TableSchemaInfo
    res_fail = answer_sql_question(
        "List incidents",
        settings,
        schema_tables=[TableSchemaInfo(table_name="incidents", row_count=12, columns=[("incident_id", "text")])],
        llm=bad_llm,
    )
    assert res_fail.error is not None
    assert "valid JSON" in res_fail.error


def test_policy_only_vs_confirmed_violation_and_missing_inventory(tmp_path):
    # Policy documents alone without any confirmed log/SQL exposure must stay POLICY_ONLY / INCONCLUSIVE, never CONFIRMED violation
    settings = _repo_settings(tmp_path)
    docs_only = [
        DocumentSearchOutput(
            status="ok",
            query="S3 ACL policy",
            chunks=[
                DocumentChunkRecord(
                    chunk_id="pol:c0",
                    source="Cloud_Configuration_Standard.pdf",
                    file_type="pdf",
                    page=1,
                    text="All S3 buckets must enforce private ACLs unless exception signed.",
                )
            ],
        )
    ]

    state = run_business_investigation(
        "Investigate cloud storage exposure involving PII and SDK information",
        settings,
        max_iterations=3,
        enable_rate_limit_sleep=False,
        understanding_llm=_StubLLM(RuntimeError("offline")),
        planner_llm=_StubLLM(
            InvestigationPlan(
                main_question="Investigate cloud storage exposure",
                subquestions=["Check policies"],
                hypotheses=[
                    InvestigationHypothesis(
                        hypothesis_id="H1",
                        statement="S3 bucket was exposed publicly.",
                        required_evidence="PUT_BUCKET_ACL public-read log.",
                    )
                ],
                planned_steps=[
                    InvestigationStepPlan(step_id="S1", subquestion="Docs", source_type="documents", query_text="S3 ACL"),
                ],
            )
        ),
        report_llm=_StubLLM(RuntimeError("offline")),
        discovery_fn=lambda pu, cfg: DataDiscoverySummary(
            document_count=1,
            chunk_count=1,
            document_sources=[{"source": "Cloud_Configuration_Standard.pdf"}],
            missing_data_gaps=["Missing resource inventory lists"],
        ),
        document_tool_fn=lambda q, cfg, vector_store=None: docs_only[0],
    )

    assert state["plan"].hypotheses[0].status == "inconclusive"
    assert state["completion_status"] in ("Partially complete", "Incomplete")
    assert all(f.evidence_classification == "POLICY_ONLY" for f in state["verified_findings"])
    q1 = next(q for q in state["question_answers"] if q.question_number == 1)
    q9 = next(q for q in state["question_answers"] if q.question_number == 9)
    assert q1.classification == "POLICY_ONLY"
    assert q9.classification == "POLICY_ONLY"
    assert state["claim_matrix"]


def test_email_and_slack_failures_and_source_execution_transparency():
    settings = _repo_settings()

    def failing_email(_q, _s):
        raise RuntimeError("Email mailbox service timeout")

    def failing_slack(_q, _s):
        raise RuntimeError("Slack archive unreadable")

    state = run_business_investigation(
        "Investigate cloud storage exposure involving PII and SDK on mwi-staging-webrtc-sdk-01",
        settings,
        max_iterations=3,
        enable_rate_limit_sleep=False,
        understanding_llm=_StubLLM(RuntimeError("offline")),
        planner_llm=_StubLLM(
            InvestigationPlan(
                main_question="Investigate exposure",
                subquestions=["Check docs", "Check logs & comms", "Check SQL"],
                hypotheses=[
                    InvestigationHypothesis(
                        hypothesis_id="H1",
                        statement="mwi-staging-webrtc-sdk-01 was exposed externally.",
                        required_evidence="ACL + GET_OBJECT logs",
                    )
                ],
                planned_steps=[
                    InvestigationStepPlan(step_id="S1", subquestion="Docs", source_type="documents", query_text="mwi-staging-webrtc-sdk-01"),
                    InvestigationStepPlan(step_id="S2", subquestion="Logs & comms", source_type="multi", query_text="mwi-staging-webrtc-sdk-01"),
                ],
            )
        ),
        report_llm=_StubLLM(RuntimeError("offline")),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(
            status="ok",
            query=q,
            chunks=[
                DocumentChunkRecord(
                    chunk_id="r:c1",
                    source="Data_Breach_Response_Playbook.pdf",
                    file_type="pdf",
                    page=1,
                    text="SEV-1 notification window is strictly 2 hours from detected_at.",
                )
            ],
        ),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(
            status="ok",
            question=q,
            sql="SELECT incident_id, severity, detected_at, notified_at, owner_id FROM incidents WHERE incident_id='INC-2026-019'",
            table_names=["incidents"],
            columns=["incident_id", "severity", "detected_at", "notified_at", "owner_id"],
            rows=[
                {
                    "incident_id": "INC-2026-019",
                    "severity": "SEV-1",
                    "detected_at": "2026-11-12T14:10:00Z",
                    "notified_at": "2026-11-12T19:45:00Z",
                    "owner_id": "EMP-015",
                }
            ],
            row_count=1,
            row_citations=["[SQL: incidents:INC-2026-019]"],
            supporting_summary="INC-2026-019 detected 14:10Z, notified 19:45Z [SQL: incidents:INC-2026-019]",
        ),
        emails_tool_fn=failing_email,
        slack_tool_fn=failing_slack,
    )

    # Source transparency accurately distinguishes failed vs successful sources and flags Partially complete
    exec_by_src = {s.source_name: s for s in state["source_execution"]}
    assert exec_by_src["documents"].status == "relevant_evidence"
    assert exec_by_src["sql"].status == "relevant_evidence"
    assert exec_by_src["logs"].status == "relevant_evidence"
    assert exec_by_src["emails"].status == "failed"
    assert exec_by_src["slack"].status == "failed"
    assert state["completion_status"] == "Partially complete"
    assert any("search_emails error" in e for e in state["errors"])
    assert any("search_slack error" in e for e in state["errors"])

    # Deterministic 10-question checklist and Claim-to-Evidence matrix verified with organizer citations
    q_map = {q.question_number: q for q in state["question_answers"]}
    assert len(q_map) == 10
    assert q_map[1].classification == "CONFIRMED"
    assert "mwi-staging-webrtc-sdk-01" in q_map[1].answer
    assert q_map[2].classification == "CONFIRMED"
    assert "10.42.8.87" in q_map[2].answer
    assert q_map[3].classification == "CONFIRMED"
    assert "payout_ledger_q3_2026.csv" in q_map[3].answer
    assert "webrtc_sdk_v3_internal.tar.gz" in q_map[3].answer
    assert q_map[5].classification == "CONFIRMED"
    assert "198.51.100.77" in q_map[5].answer
    assert q_map[9].classification == "CONFIRMED"
    assert "335" in q_map[9].answer  # 5h35m = 335 minutes SLA breach

    # Claim matrix retains authentic organizer citations, never [LOG: LOG-1]
    all_cites = [ref for c in state["claim_matrix"] for ref in c.source_references]
    assert any(ref.startswith("[LOG: cloud_acl_audit.json:") for ref in all_cites)
    assert any(ref == "[DOC: Data_Breach_Response_Playbook.pdf#p1]" for ref in all_cites)
    assert any("[SQL: incidents:INC-2026-019]" in ref for ref in all_cites)
    assert not any("[LOG: LOG-" in ref for ref in all_cites)


def test_zero_result_and_unexecuted_source_transparency_and_completion_status():
    disc = DataDiscoverySummary(
        document_count=1,
        chunk_count=2,
        sql_tables=[{"table_name": "incidents", "row_count": 12, "columns": []}],
        log_files=[{"file": "cloud_acl_audit.json", "lines": 8000, "records": 8000}],
        email_count=200,
        slack_message_count=650,
    )
    from src.investigation_schemas import ToolExecutionEntry

    hist = [
        ToolExecutionEntry(iteration=1, step_id="S1", tool_name="search_documents", query="q", status="ok", result_count=2),
        ToolExecutionEntry(iteration=1, step_id="S1", tool_name="search_emails", query="q", status="zero_results", result_count=0),
        ToolExecutionEntry(iteration=1, step_id="S1", tool_name="query_business_database", query="q", status="error", result_count=0, summary="JSON error"),
    ]
    summary = compute_source_execution_summary(disc, {"documents", "sql", "logs", "emails", "slack"}, hist)
    by_name = {s.source_name: s for s in summary}
    assert by_name["documents"].status == "relevant_evidence"
    assert by_name["emails"].status == "zero_results"
    assert by_name["sql"].status == "failed"
    assert by_name["logs"].status == "not_executed"
    assert by_name["slack"].status == "not_executed"

    comp_status, reason = compute_completion_status(summary, [], [], [])
    assert comp_status in ("Partially complete", "Incomplete")
    assert "failed sources: sql" in reason
    assert "unexecuted selected sources: logs, slack" in reason
