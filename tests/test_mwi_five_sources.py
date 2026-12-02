from __future__ import annotations

from pathlib import Path

import pytest

from src.comms_logs import (
    get_five_source_availability,
    search_emails_data,
    search_logs_data,
    search_slack_data,
)
from src.config import Settings
from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.investigation_graph import run_business_investigation
from src.models import EvidenceItem, RagResponse
from src.orchestrator import _deterministic_fallback_report, _extract_orchestrator_leads, run_orchestrator
from src.orchestrator_schemas import (
    DocumentChunkRecord,
    DocumentSearchOutput,
    EvidenceRecord,
    QueryClassification,
    SqlQueryOutput,
)
from src.sqlite_executor import execute_sqlite_readonly, get_sqlite_path, inspect_sqlite_schema
from src.tools import (
    query_business_database,
    search_documents,
    search_emails_tool,
    search_logs_tool,
    search_slack_tool,
)


def _settings_with_repo_data(data_dir: Path | None = None) -> Settings:
    root = data_dir or Path("data").resolve()
    return Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.5-flash-lite",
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


class _FixedRouterLLM:
    def __init__(self, out: QueryClassification | Exception):
        self._out = out

    def invoke(self, _messages):
        if isinstance(self._out, Exception):
            raise self._out
        return self._out


class _FixedTextLLM:
    def __init__(self, content: str):
        self._content = content

    def invoke(self, _messages):
        return type("Resp", (), {"content": self._content})()


def test_five_source_availability_reflects_actual_dataset():
    settings = _settings_with_repo_data()
    avail = get_five_source_availability(settings)

    assert avail["documents"]["files_in_folder"] >= 30

    assert avail["sqlite"]["available"] is True
    assert avail["sqlite"]["tables"] == 11
    assert avail["sqlite"]["rows"] == 3299

    assert avail["logs"]["available"] is True
    assert avail["logs"]["files"] == 6
    assert avail["logs"]["records"] >= 40000

    assert avail["emails"]["available"] is True
    assert avail["emails"]["emails"] == 200
    assert avail["emails"]["attachments"] == 2

    assert avail["slack"]["available"] is True
    assert avail["slack"]["messages"] == 650
    assert avail["slack"]["channels"] == 7


def test_document_only_citation_preserves_pdf_page_and_md_section():
    settings = _settings_with_repo_data()

    def fake_retrieve(query, store, _settings, top_k=None):
        return [
            EvidenceItem(
                label="E1",
                source="mwi_payout_policy.pdf",
                file_type="pdf",
                page=2,
                chunk_index=1,
                start_index=0,
                document_id="doc-p2",
                score=0.11,
                content="Creator payouts require Tier 1 KYC verification.",
            ),
            EvidenceItem(
                label="E2",
                source="incident_runbook.md",
                file_type="md",
                page=None,
                chunk_index=0,
                start_index=0,
                document_id="doc-md1",
                score=0.15,
                content="## RTMP Failover Procedure\nSwitch ingest region within 5 minutes.",
            ),
        ]

    doc_out = search_documents("payout policy KYC", settings, vector_store=object(), retrieve_fn=fake_retrieve)
    records = build_evidence_records(doc_out, None)

    assert doc_out.status == "ok"
    assert records[0].source_reference == "[DOC: mwi_payout_policy.pdf#p2]"
    assert records[1].source_reference == "[DOC: incident_runbook.md#RTMP Failover Procedure]"


def test_sqlite_readonly_citations_and_unsafe_sql_rejection():
    settings = _settings_with_repo_data()
    db_path = get_sqlite_path(settings)
    tables = inspect_sqlite_schema(db_path, sample_limit=1)
    assert any(t.table_name == "creators" and t.row_count == 120 for t in tables)

    res, row_cites = execute_sqlite_readonly(
        "SELECT creator_id, handle, tier FROM sqlite.creators ORDER BY creator_id LIMIT 3",
        db_path,
        settings,
    )
    assert res.row_count == 3
    assert len(row_cites) == 3
    assert all(c.startswith("[SQL: creators:") for c in row_cites)

    # Read-only guard rejects destructive statements, catalog tables, unknown tables, and writes
    for bad_sql in (
        "DELETE FROM creators",
        "DROP TABLE payouts",
        "INSERT INTO creators (creator_id) VALUES ('CR-X')",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM sqlite.sqlite_master",
        "SELECT * FROM sqlite.nonexistent_table",
        "PRAGMA writable_schema = ON",
    ):
        with pytest.raises(ValueError):
            execute_sqlite_readonly(bad_sql, db_path, settings)


def test_sqlite_sql_only_orchestration_uses_mwi_sqlite_without_pg():
    settings = _settings_with_repo_data()

    def fake_sql_qa(question, _settings, **kwargs):
        db_path = get_sqlite_path(_settings)
        exec_res, cites = execute_sqlite_readonly(
            "SELECT incident_id, severity, title FROM incidents ORDER BY incident_id LIMIT 2",
            db_path,
            _settings,
        )
        return type(
            "FakeSqlAnswer",
            (),
            {
                "answer": "Returned top 2 incidents.",
                "sql": exec_res.sql,
                "columns": exec_res.columns,
                "rows": exec_res.rows,
                "row_count": exec_res.row_count,
                "truncated": exec_res.truncated,
                "execution_ms": exec_res.execution_ms,
                "table_names": ["incidents"],
                "row_citations": cites,
                "schema_empty": False,
                "error": None,
                "model_used": "fake",
            },
        )()

    out = run_orchestrator(
        "List incidents from SQLite",
        settings,
        classifier_llm=_FixedRouterLLM(
            QueryClassification(
                route="sql",
                selected_tools=["sql"],
                sql_question="List top 2 incidents",
                analysis_goal="Look up incidents.",
                explanation="Structured lookup.",
            )
        ),
        synthesis_llm=_FixedTextLLM(
            "## Executive summary\nOk\n## Key findings\n- [SQL: incidents:INC-001]\n"
            "## Supporting evidence\nOk\n## Source references\n- [SQL: incidents:INC-001]\n"
            "## Possible explanations\nNone\n## Limitations or missing evidence\nNone"
        ),
        sql_tool_fn=lambda q, s: query_business_database(q, s, sql_qa_fn=fake_sql_qa),
    )

    sql_recs = [r for r in out["evidence_records"] if r.source_type == "sql"]
    assert sql_recs
    assert "[SQL: incidents:" in sql_recs[0].source_reference
    assert out["classification"].route == "sql"
    assert "search_documents" not in out["tools_executed"]


def test_log_only_retrieval_preserves_line_numbers_across_log_csv_ndjson():
    settings = _settings_with_repo_data()

    # .log file search
    log_hits = search_logs_data("STREAM_START", settings.data_dir, filename="rtmp_ingest.log", limit=5)
    assert log_hits
    assert log_hits[0]["citation"].startswith("[LOG: rtmp_ingest.log:")
    assert log_hits[0]["timestamp_utc"].endswith("Z")
    # Verify exact line number matches physical file line
    first_ln = log_hits[0]["line_number"]
    physical_line = (settings.data_dir / "logs" / "rtmp_ingest.log").read_text(encoding="utf-8").splitlines()[first_ln - 1]
    assert log_hits[0]["line"][:40] in physical_line

    # .csv file search (header is line 1, data starts >= line 2)
    csv_hits = search_logs_data("FAILED", settings.data_dir, filename="payment_gateway.csv", limit=5)
    assert csv_hits
    assert all(h["line_number"] >= 2 for h in csv_hits)
    assert csv_hits[0]["citation"] == f"[LOG: payment_gateway.csv:{csv_hits[0]['line_number']}]"

    # NDJSON .json file search
    acl_hits = search_logs_data("DENIED", settings.data_dir, filename="cloud_acl_audit.json", limit=5)
    assert acl_hits
    assert acl_hits[0]["citation"] == f"[LOG: cloud_acl_audit.json:{acl_hits[0]['line_number']}]"

    tool_recs = search_logs_tool("rtmp error", settings, limit=5)
    assert tool_recs
    assert all(r.source_type == "log" and r.source_reference.startswith("[LOG: ") for r in tool_recs)


def test_email_only_and_attachment_citations():
    settings = _settings_with_repo_data()
    # Match attachment content linked to EM-0018 or EM-0070
    hits = search_emails_data("Apex Audio", settings.data_dir, limit=5)
    assert hits
    assert any(h["citation"] == "[EMAIL: EM-0018]" for h in hits)
    em18 = next(h for h in hits if h["email_id"] == "EM-0018")
    assert "dmca_notice_apex_audio_vortex.txt" in em18["attachments"]
    assert em18["timestamp_utc"].endswith("Z")

    recs = search_emails_tool("hdfc fraud alert", settings, limit=5)
    assert any(r.source_reference == "[EMAIL: EM-0070]" for r in recs)


def test_slack_only_retrieval_resolves_channel_user_and_threads():
    settings = _settings_with_repo_data()
    hits = search_slack_data("rtmp ingest", settings.data_dir, limit=5)
    assert hits
    first = hits[0]
    assert first["citation"].startswith("[SLACK: ")
    assert str(first["channel"]).startswith("#")
    assert first["timestamp_utc"].endswith("Z")
    assert isinstance(first["thread_message_ids"], list)

    recs = search_slack_tool("rtmp", settings, limit=5)
    assert recs
    assert all(r.source_type == "slack" and r.source_reference.startswith("[SLACK: ") for r in recs)


def test_multi_source_orchestrator_deduplicates_and_tracks_utc_timeline():
    settings = _settings_with_repo_data()

    # Return duplicate records intentionally from logs tool to verify deduplication
    dup_rec = EvidenceRecord(
        evidence_id="LOG-1",
        source_type="log",
        source_file="infra_alerts.log",
        source_name="infra_alerts.log",
        source_reference="[LOG: infra_alerts.log:12]",
        source_identifier="infra_alerts.log:12",
        timestamp_utc="2026-10-15T14:22:00Z",
        content="ALERT CPU threshold exceeded",
    )

    out = run_orchestrator(
        "Correlate incident timeline across logs, emails, slack, docs, and SQL",
        settings,
        classifier_llm=_FixedRouterLLM(
            QueryClassification(
                route="multi",
                selected_tools=["documents", "sql", "logs", "emails", "slack"],
                document_query="incident policy",
                sql_question="incident table",
                comms_logs_query="incident",
                analysis_goal="Reconstruct timeline.",
                explanation="Needs all 5 sources.",
            )
        ),
        synthesis_llm=_FixedTextLLM(
            "## Executive summary\nDone\n## Key findings\n- [LOG: infra_alerts.log:12]\n"
            "## Supporting evidence\nOk\n## Source references\n- [LOG: infra_alerts.log:12]\n"
            "## Possible explanations\nH1\n## Limitations or missing evidence\nNone"
        ),
        document_tool_fn=lambda q, s, vector_store=None: DocumentSearchOutput(
            status="ok",
            query=q,
            chunks=[
                DocumentChunkRecord(
                    source="sop.pdf",
                    file_type="pdf",
                    page=1,
                    chunk_id="c1",
                    chunk_index=0,
                    score=0.1,
                    text="Escalation SLA is 15 minutes.",
                )
            ],
        ),
        sql_tool_fn=lambda q, s: SqlQueryOutput(
            status="ok",
            question=q,
            sql="SELECT incident_id FROM incidents",
            table_names=["incidents"],
            columns=["incident_id"],
            rows=[{"incident_id": "INC-001", "started_at_utc": "2026-10-15T14:20:00Z"}],
            row_count=1,
            row_citations=["[SQL: incidents:INC-001]"],
        ),
        logs_tool_fn=lambda q, s: [dup_rec, dup_rec.model_copy(update={"evidence_id": "LOG-2"})],
        emails_tool_fn=lambda q, s: [
            EvidenceRecord(
                evidence_id="EMAIL-1",
                source_type="email",
                source_file="emails.json",
                source_name="emails.json",
                source_reference="[EMAIL: EM-0001]",
                source_identifier="EM-0001",
                timestamp_utc="2026-10-15T14:30:00Z",
                content="Subject: Escalation",
            )
        ],
        slack_tool_fn=lambda q, s: [
            EvidenceRecord(
                evidence_id="SLACK-1",
                source_type="slack",
                source_file="messages.json",
                source_name="messages.json",
                source_reference="[SLACK: MSG-0001]",
                source_identifier="MSG-0001",
                timestamp_utc="2026-10-15T14:25:00Z",
                content="#incident-war-room checking alerts",
            )
        ],
    )

    log_recs = [r for r in out["evidence_records"] if r.source_type == "log"]
    assert len(log_recs) == 1  # Duplicate log evidence collapsed
    src_types = {r.source_type for r in out["evidence_records"]}
    assert src_types == {"document", "sql", "log", "email", "slack"}


def test_cross_source_conflict_missing_and_failed_source_handling():
    # Conflict detection: doc says ₹100, SQL says 250
    doc_out = DocumentSearchOutput(
        status="ok",
        query="payout",
        chunks=[
            DocumentChunkRecord(
                source="brief.pdf",
                file_type="pdf",
                page=3,
                chunk_id="c3",
                chunk_index=0,
                score=0.1,
                text="Total payout reported as 100.",
            )
        ],
    )
    sql_out = SqlQueryOutput(
        status="ok",
        question="payout",
        sql="SELECT amount FROM payouts",
        table_names=["payouts"],
        columns=["amount"],
        rows=[{"amount": 250.0}],
        row_count=1,
        row_citations=["[SQL: payouts:PAY-1]"],
    )
    recs = build_evidence_records(doc_out, sql_out)
    analysis = analyze_evidence(recs, doc_out, sql_out, analysis_goal="Compare payout figures")
    assert analysis.conflicts

    # Failed source access in orchestrator degrades gracefully without crashing
    settings = _settings_with_repo_data(Path("/nonexistent_mwi_path"))
    assert search_logs_data("test", settings.data_dir) == []
    assert search_emails_data("test", settings.data_dir) == []
    assert search_slack_data("test", settings.data_dir) == []

    def failing_logs(_q, _s):
        raise RuntimeError("Logs storage unreachable")

    out = run_orchestrator(
        "Check logs and report missing data",
        settings,
        classifier_llm=_FixedRouterLLM(
            QueryClassification(
                route="logs",
                selected_tools=["logs"],
                comms_logs_query="error",
                analysis_goal="Check logs",
                explanation="Log lookup",
            )
        ),
        synthesis_llm=_FixedTextLLM(
            "## Executive summary\nUnavailable\n## Key findings\n- None\n"
            "## Supporting evidence\nNone\n## Source references\nNone\n"
            "## Possible explanations\nNone\n## Limitations or missing evidence\nLogs unreachable"
        ),
        logs_tool_fn=failing_logs,
        list_tables_fn=lambda _s: [],
        doc_stats_fn=lambda _s: {"document_count": 0},
    )
    assert out["tool_status"]["search_logs"] == "error"
    assert any("search_logs failed" in e for e in out["errors"])


def test_investigation_workflow_builds_chronological_utc_timeline_and_honors_enabled_sources():
    settings = _settings_with_repo_data()

    class _SeqPlanLLM:
        def invoke(self, _messages):
            raise RuntimeError("Force deterministic 5-source plan")

    res = run_business_investigation(
        "Investigate why RTMP ingest errors and HDFC fraud alerts happened together",
        settings,
        max_iterations=5,
        enable_rate_limit_sleep=False,
        understanding_llm=_SeqPlanLLM(),
        planner_llm=_SeqPlanLLM(),
        report_llm=_FixedTextLLM("## 1. Executive summary\nOk"),
        enabled_sources=["logs", "emails", "slack"],
    )

    tools_used = {h.tool_name for h in res["tool_history"]}
    assert "search_documents" not in tools_used
    assert "query_business_database" not in tools_used
    assert tools_used.issubset({"search_logs", "search_emails", "search_slack"})
    assert res["utc_timeline"] == sorted(
        res["utc_timeline"],
        key=lambda x: (x["timestamp_utc"], x["source_type"], x["evidence_id"]),
    )


def test_extract_orchestrator_leads_discovers_ids_buckets_files_and_names():
    doc_res = DocumentSearchOutput(
        status="ok",
        query="q",
        chunks=[
            DocumentChunkRecord(
                chunk_id="1",
                source="Policy.pdf",
                file_type="pdf",
                page=2,
                chunk_index=0,
                score=0.81,
                text=(
                    "See Section 4.2 of Cloud_Configuration_Standard.pdf for CR-999 and OVR-200. "
                    "Referenced bucket s3://mwi-test-bucket-99/archive_v1.tar.gz"
                ),
            )
        ],
    )
    sql_res = SqlQueryOutput(
        status="ok",
        question="q",
        sql="SELECT creator_id, handle FROM creators",
        columns=["creator_id", "handle"],
        rows=[{"creator_id": "CR-999", "handle": "NorthStar"}],
        row_count=1,
        supporting_summary="Found CR-999",
    )
    log_recs = [
        EvidenceRecord(
            evidence_id="LOG-1",
            source_type="log",
            source_name="Logs",
            source_identifier="cloud_acl_audit.json:100",
            source_reference="[LOG: cloud_acl_audit.json:100]",
            content="ACL change by EMP-777 on mwi-test-bucket-99 exposing ledger_99.csv",
            relevance=0.9,
        )
    ]

    leads = _extract_orchestrator_leads(doc_res, sql_res, log_recs)
    for expected in ("CR-999", "OVR-200", "EMP-777", "mwi-test-bucket-99", "archive_v1.tar.gz", "ledger_99.csv", "NorthStar"):
        assert expected in leads


def test_orchestrator_propagates_log_leads_into_emails_and_slack_and_groups_fallback_evidence():
    settings = _settings_with_repo_data()
    seen_queries: dict[str, str] = {}

    def fake_logs(q, _s):
        seen_queries["logs"] = q
        return [
            EvidenceRecord(
                evidence_id="LOG-1",
                source_type="log",
                source_name="Logs",
                source_identifier="audit.log:42",
                source_reference="[LOG: audit.log:42]",
                content="Modified mwi-demo-bucket-77 containing sample_export.csv via EMP-888",
                timestamp_utc="2026-11-10T14:22:18Z",
                relevance=0.95,
            )
        ]

    def fake_emails(q, _s):
        seen_queries["emails"] = q
        return [
            EvidenceRecord(
                evidence_id="EM-1",
                source_type="email",
                source_name="Emails",
                source_identifier="EM-9001",
                source_reference="[EMAIL: EM-9001]",
                content="Exception approval from EMP-888 for bucket rollout",
                timestamp_utc="2026-11-10T15:00:00Z",
                relevance=0.88,
            )
        ]

    def fake_slack(q, _s):
        seen_queries["slack"] = q
        return [
            EvidenceRecord(
                evidence_id="SL-1",
                source_type="slack",
                source_name="Slack",
                source_identifier="SL-9002",
                source_reference="[SLACK: SL-9002]",
                content="Discussed sample_export.csv exposure in #secops",
                timestamp_utc="2026-11-10T16:00:00Z",
                relevance=0.86,
            )
        ]

    class _FailSynthLLM:
        def invoke(self, _messages):
            raise RuntimeError("Force deterministic fallback report")

    out = run_orchestrator(
        "Which storage bucket leaked files and who approved it?",
        settings,
        classifier_llm=_FixedRouterLLM(
            QueryClassification(
                route="multi",
                selected_tools=["logs", "emails", "slack"],
                comms_logs_query="storage bucket leaked files",
                analysis_goal="Find bucket, files, approver",
                explanation="Multi-source check",
            )
        ),
        synthesis_llm=_FailSynthLLM(),
        logs_tool_fn=fake_logs,
        emails_tool_fn=fake_emails,
        slack_tool_fn=fake_slack,
        list_tables_fn=lambda _s: [],
        doc_stats_fn=lambda _s: {"document_count": 0},
    )

    assert "mwi-demo-bucket-77" in seen_queries["emails"]
    assert "sample_export.csv" in seen_queries["emails"]
    assert "EMP-888" in seen_queries["slack"]

    report = out["final_response"]
    for heading in (
        "## Executive summary",
        "## Key findings",
        "## Supporting evidence",
        "## Source references",
        "## Possible explanations",
        "## Limitations or missing evidence",
    ):
        assert heading in report
    assert "- **Operational Logs:**" in report
    assert "- **Emails:**" in report
    assert "- **Slack Logs:**" in report

    direct_fallback = _deterministic_fallback_report(
        out["question"],
        out["evidence_records"],
        out["analysis"],
        out["errors"],
    )
    assert "## Supporting evidence" in direct_fallback

