from __future__ import annotations

from pathlib import Path

from src.comms_logs import search_logs_data
from src.config import Settings
from src.infrastructure_analysis import (
    analyze_infrastructure_telemetry,
    filter_irrelevant_infra_records,
    is_infrastructure_investigation_query,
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
    def __init__(self, value):
        self.value = value

    def invoke(self, _messages):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

    def with_structured_output(self, _schema):
        return self


def test_direct_oom_log_retrieval_and_irrelevant_noise_filtering():
    settings = _repo_settings()
    assert is_infrastructure_investigation_query(
        "Investigate streaming infrastructure reliability issues, live-stream ingestion failures, disconnections, or latency."
    )

    hits = search_logs_data(
        "2026-11-14 ERR_DROP_CONN ingest-bom-03 buffer pool Out of memory",
        settings.data_dir,
        limit=15,
    )
    cites = {h["citation"] for h in hits}
    assert "[LOG: rtmp_ingest.log:9062]" in cites
    assert "[LOG: rtmp_ingest.log:9063]" in cites
    assert "[LOG: rtmp_ingest.log:9064]" in cites
    # Routine SSH logout, VPN SAML, and healthy RTMP handshake records must NOT rank into infra results
    assert "[LOG: auth_access.log:4461]" not in cites
    assert "[LOG: auth_access.log:3]" not in cites
    assert "[LOG: rtmp_ingest.log:13]" not in cites

    mixed = [
        EvidenceRecord(evidence_id="L1", source_type="log", source_file="auth_access.log", source_reference="[LOG: auth_access.log:4461]", content="Received disconnect from 10.42.8.87 port 51422: session closed by user EMP-087."),
        EvidenceRecord(evidence_id="L2", source_type="log", source_file="auth_access.log", source_reference="[LOG: auth_access.log:3]", content="Accepted SSO SAML assertion for EMP-020"),
        EvidenceRecord(evidence_id="L3", source_type="log", source_file="rtmp_ingest.log", source_reference="[LOG: rtmp_ingest.log:13]", content="Accepted RTMP publish handshake for stream CR-602 over TLS edge tunnel."),
        EvidenceRecord(evidence_id="L4", source_type="log", source_file="rtmp_ingest.log", source_reference="[LOG: rtmp_ingest.log:9063]", content="kernel: Out of memory: Killed process 8821 (transcoder)"),
    ]
    cleaned = filter_irrelevant_infra_records(mixed, "Investigate streaming infrastructure live-stream ingestion failures")
    assert [r.source_reference for r in cleaned] == ["[LOG: rtmp_ingest.log:9063]"]


def test_deterministic_infra_metrics_missing_denominators_and_categories(tmp_path):
    settings = _repo_settings()
    infra = analyze_infrastructure_telemetry(settings.data_dir)
    assert infra["available"] is True

    m = infra["metrics"]
    assert m["rtmp_total_lines"] == 10000
    assert m["stream_start_events"] == 1505
    assert m["stream_end_events"] == 1434
    assert m["err_drop_conn_count"] == 180
    assert m["err_drop_unique_creators"] == 120
    assert m["stream_key_rotated_events"] == 1420
    assert m["node_err_drop_distribution"] == {"ingest-bom-03": 180}
    assert m["hls_packaging_failure_lines_in_rtmp_log"] == 0
    # Missing metric denominators & viewer telemetry must never be fabricated
    assert "UNAVAILABLE" in m["session_failure_rate"]
    assert "session_id" in m["session_failure_rate"]
    assert "UNAVAILABLE" in m["reconnection_latency"]
    assert "UNAVAILABLE" in m["cdn_failure_counts"]
    assert "UNAVAILABLE" in m["playback_metrics"]

    # Three strictly separated incident categories
    cats = infra["incident_categories"]
    assert cats["A_infrastructure_software_incidents"][0]["incident_id"] == "INC-2026-020"
    assert cats["B_security_induced_service_interruptions"][0]["incident_id"] == "INC-2026-019"
    assert cats["B_security_induced_service_interruptions"][0]["affected_creators"] == 1420
    cat_c_ids = {c["incident_id"] for c in cats["C_historical_service_incidents"]}
    assert {"INC-2026-008", "INC-2026-009", "INC-2026-011", "INC-2026-012"}.issubset(cat_c_ids)

    # Deployment rollout accuracy: staging soak vs EM-0154 partial vs EM-0165 full fleet
    dep = infra["deployment_status"]
    assert "v4.2.2-rc1" in dep["staging_soak_validation"]["build"]
    em154_stage = next(s for s in dep["production_rollout_stages"] if "EM-0154" in s["status"])
    assert "ingest-bom-02 and ingest-bom-04" in em154_stage["detail"]
    assert "ingest-bom-03 was still pending/scheduled" in em154_stage["detail"]
    assert any("EM-0165" in s["detail"] for s in dep["production_rollout_stages"])

    # Viewer impact limits explicitly distinguished from directly affected creators
    bi = infra["business_impact"]
    assert "120 unique creators" in bi["directly_affected_creators"]
    assert "1420 creators" in bi["directly_affected_creators"] or "1,420 creators" in bi["directly_affected_creators"]
    assert "UNAVAILABLE" in bi["estimated_viewer_impact"]
    assert "UNQUANTIFIED" in bi["unquantified_playback_interruptions"]

    # Missing raw rtmp_ingest.log reports direct log verification unavailable cleanly
    empty_res = analyze_infrastructure_telemetry(tmp_path)
    assert any("unavailable" in g.lower() for g in empty_res["data_gaps"])


def test_infra_hypothesis_evolution_and_completion_status():
    settings = _repo_settings()
    res = run_business_investigation(
        "Investigate streaming infrastructure reliability issues at MWI including ingestion failures, disconnections, and latency.",
        settings,
        max_iterations=2,
        enable_rate_limit_sleep=False,
        understanding_llm=_StubLLM(RuntimeError("offline")),
        planner_llm=_StubLLM(
            InvestigationPlan(
                main_question="Investigate MWI streaming reliability",
                subquestions=["Check RTMP ingest logs", "Check incidents & comms"],
                hypotheses=[
                    InvestigationHypothesis(
                        hypothesis_id="H1",
                        statement="Recurring ingestion failures were caused by RTMP authentication bottlenecks and transcoding service instability.",
                        required_evidence="rtmp_ingest.log and auth logs",
                    ),
                    InvestigationHypothesis(
                        hypothesis_id="H2",
                        statement="CDN distribution failures and network instability caused November live-stream disconnections.",
                        required_evidence="CDN/ingest logs",
                    ),
                    InvestigationHypothesis(
                        hypothesis_id="H3",
                        statement="Transcoder buffer v4.2.1-rc2 memory leak triggered OOM kills on ingest-bom-03.",
                        required_evidence="rtmp_ingest.log and SRE emails",
                    ),
                ],
                planned_steps=[
                    InvestigationStepPlan(step_id="S1", subquestion="Docs", source_type="documents", query_text="RTMP ingest transcoder v4.2.1-rc2"),
                    InvestigationStepPlan(step_id="S2", subquestion="Multi", source_type="multi", query_text="2026-11-14 ERR_DROP_CONN OOM ingest-bom-03 INC-2026-019"),
                ],
            )
        ),
        report_llm=_StubLLM(RuntimeError("503 UNAVAILABLE")),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(
            status="ok",
            query=q,
            chunks=[
                DocumentChunkRecord(
                    chunk_id="tc:0",
                    source="changelog_transcoder_v4.txt",
                    file_type="txt",
                    section="INC-2026-020",
                    text="v4.2.1-rc2 AAC decode frame descriptor leak caused OOM kill on ingest-bom-03.",
                )
            ],
        ),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(
            status="ok",
            question=q,
            sql="SELECT incident_id, title FROM incidents",
            table_names=["incidents"],
            columns=["incident_id", "title"],
            rows=[{"incident_id": "INC-2026-020", "title": "RTMP Ingest Node ingest-bom-03 OOM Outage"}],
            row_count=1,
            row_citations=["[SQL: incidents:INC-2026-020]"],
        ),
    )

    hyps = {h.hypothesis_id: h for h in res["plan"].hypotheses}
    # Mixed auth + transcoder hypothesis cannot be blindly 'supported'
    assert hyps["H1"].status == "inconclusive"
    # Unsupported Q4 CDN/network hypothesis is refuted as 'not_supported'
    assert hyps["H2"].status == "not_supported"
    # Root-cause memory leak hypothesis is 'confirmed'
    assert hyps["H3"].status == "confirmed"
    # Emergent security key-rotation hypothesis H4 added and 'confirmed'
    assert hyps["H4"].status == "confirmed"
    assert "1,420" in hyps["H4"].statement

    # Claim matrix must contain direct Nov 14 log lines and NEVER auth_access.log routine noise
    cm_refs = " ".join(c for cm in res["claim_matrix"] for c in cm.source_references)
    assert "[LOG: rtmp_ingest.log:9062]" in cm_refs or "[LOG: rtmp_ingest.log:9063]" in cm_refs
    assert "auth_access.log:4461" not in cm_refs
    assert "auth_access.log:3" not in cm_refs
    assert "rtmp_ingest.log:13" not in cm_refs

    # Scoped infra investigation completes cleanly while explicitly documenting missing metrics in Section 12
    assert res["completion_status"] == "Complete"
    assert "session_id" in res["final_report"]
    assert "EM-0154" in res["final_report"]
    assert "Category A" in res["final_report"]
    assert "Category B" in res["final_report"]
    assert "Category C" in res["final_report"]
