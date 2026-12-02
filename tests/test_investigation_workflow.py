from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.config import Settings
from src.investigation_graph import run_business_investigation
from src.investigation_schemas import (
    DataDiscoverySummary,
    InvestigationHypothesis,
    InvestigationPlan,
    InvestigationStepPlan,
    ProblemUnderstanding,
)
from src.models import TableSchemaInfo
from src.orchestrator_schemas import DocumentChunkRecord, DocumentSearchOutput, SqlQueryOutput


def _make_settings(tmp_path) -> Settings:
    return Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://user:pass@localhost:5432/db",
        vector_table_name="document_chunks",
        chunk_size=1000,
        chunk_overlap=150,
        retrieval_top_k=5,
        max_upload_mb=25,
        documents_dir=tmp_path,
        chat_fallback_models=("gemini-3.5-flash",),
        data_dir=tmp_path,
    )


class FakeStructuredLLM:
    def __init__(self, output) -> None:
        self.output = output

    def invoke(self, messages):
        if isinstance(self.output, Exception):
            raise self.output
        return self.output


class FakeReportLLM:
    def __init__(self, text: str | None = None) -> None:
        self.text = text or "\n".join(
            [
                "## 1. Executive summary\nSynthetic investigation summary.",
                "## 2. Business problem statement\nProblem.",
                "## 3. Investigation methodology\nIterative workflow.",
                "## 4. Key findings\nFinding [F1].",
                "## 5. Quantitative analysis\nDeterministic metrics.",
                "## 6. Qualitative findings\nDocument excerpt [DOC-1].",
                "## 7. Cross-source evidence\nLinked [DOC-1] and [SQL-1].",
                "## 8. Hypotheses supported by evidence\nH1.",
                "## 9. Alternative explanations\nAlternative.",
                "## 10. Business impact\nImpact.",
                "## 11. Recommendations\nRecommendations.",
                "## 12. Limitations and unanswered questions\nLimitations.",
                "## 13. Source references\n[DOC-1], [SQL-1].",
            ]
        )

    def invoke(self, messages):
        return SimpleNamespace(content=self.text)


@pytest.mark.parametrize(
    ("category", "problem", "metric_col", "rows", "doc_text"),
    [
        (
            "revenue_decline",
            "Why did regional SaaS revenue drop from July to September 2026? [SYNTHETIC]",
            "revenue",
            [
                {"month": "2026-07", "region": "West", "revenue": 120000.0},
                {"month": "2026-08", "region": "West", "revenue": 96000.0},
                {"month": "2026-09", "region": "West", "revenue": 84000.0},
            ],
            "Discount cap policy was relaxed in August.",
        ),
        (
            "customer_churn",
            "Why did enterprise customer churn rise in Q3 2026? [SYNTHETIC]",
            "churn_pct",
            [
                {"month": "2026-07", "segment": "SMB", "churn_pct": 2.5},
                {"month": "2026-08", "segment": "SMB", "churn_pct": 4.0},
                {"month": "2026-09", "segment": "Enterprise", "churn_pct": 5.5},
            ],
            "Onboarding ticket SLA slipped during August migration.",
        ),
        (
            "product_performance",
            "How did mobile checkout conversion perform across product versions? [SYNTHETIC]",
            "conversion_rate",
            [
                {"month": "2026-07", "product": "v1", "conversion_rate": 4.2},
                {"month": "2026-08", "product": "v2", "conversion_rate": 3.1},
                {"month": "2026-09", "product": "v2", "conversion_rate": 2.8},
            ],
            "Checkout v2 postmortem noted payment timeout retries.",
        ),
        (
            "operational_inefficiency",
            "Why did warehouse fulfillment latency double in Q3? [SYNTHETIC]",
            "avg_hours",
            [
                {"month": "2026-07", "region": "North", "avg_hours": 12.0},
                {"month": "2026-08", "region": "North", "avg_hours": 18.0},
                {"month": "2026-09", "region": "South", "avg_hours": 24.0},
            ],
            "Manual customs check added 6 hours per batch.",
        ),
        (
            "security_incident",
            "Investigate unauthorized staging bucket access and notification delay [SYNTHETIC]",
            "minutes_to_notify",
            [
                {"month": "2026-09", "severity": "SEV-1", "minutes_to_notify": 195.0},
                {"month": "2026-10", "severity": "SEV-2", "minutes_to_notify": 45.0},
            ],
            "Playbook mandates 120-minute statutory notification for SEV-1.",
        ),
    ],
)
def test_unseen_business_problem_categories(tmp_path, category, problem, metric_col, rows, doc_text) -> None:
    """Simulate all 5 unseen business problem domains using clearly labeled synthetic data."""
    settings = _make_settings(tmp_path)
    understanding = ProblemUnderstanding(
        business_objective=problem,
        problem_category=category,
        relevant_metrics=[metric_col],
        time_periods=["2026-Q3"],
        investigation_questions=[f"Quantify {metric_col}", "Check policy/postmortem docs"],
    )
    plan = InvestigationPlan(
        main_question=problem,
        subquestions=["Check quantitative trend", "Check qualitative documents"],
        hypotheses=[
            InvestigationHypothesis(
                hypothesis_id="H1",
                statement=f"{category} reflects documented operational changes.",
                required_evidence="SQL metrics and policy/postmortem excerpts",
            )
        ],
        sources_to_consult=["documents", "sql"],
        planned_steps=[
            InvestigationStepPlan(step_id="S1", subquestion="Docs", source_type="documents", query_text=problem),
            InvestigationStepPlan(step_id="S2", subquestion="SQL", source_type="sql", query_text=problem),
        ],
    )

    state = run_business_investigation(
        problem,
        settings,
        max_iterations=3,
        understanding_llm=FakeStructuredLLM(understanding),
        planner_llm=FakeStructuredLLM(plan),
        report_llm=FakeReportLLM(),
        discovery_fn=lambda pu, cfg: DataDiscoverySummary(
            document_count=1,
            chunk_count=3,
            sql_tables=[{"table_name": "synthetic_metrics", "row_count": len(rows), "columns": []}],
        ),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(
            status="ok",
            query=q,
            chunks=[
                DocumentChunkRecord(
                    chunk_id="syn:c0",
                    source=f"synthetic_{category}.pdf",
                    file_type="pdf",
                    page=2,
                    text=doc_text,
                )
            ],
        ),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(
            status="ok",
            question=q,
            sql=f"SELECT * FROM biz.synthetic_{category}",
            table_names=[f"biz.synthetic_{category}"],
            columns=list(rows[0].keys()),
            rows=rows,
            row_count=len(rows),
            supporting_summary=f"Synthetic {category} metrics returned {len(rows)} rows.",
        ),
    )

    assert state["understanding"].problem_category == category
    assert state["iteration"] == 2
    assert len(state["verified_findings"]) >= 2
    assert len(state["evidence_records"]) == 2
    assert "## 1. Executive summary" in state["final_report"]
    assert "## 13. Source references" in state["final_report"]


def test_edge_cases_missing_contradictory_failed_invalid_dates_incomplete_schema(tmp_path) -> None:
    """Test missing data, contradictory data, incorrect hypothesis, failed tool, insufficient evidence, invalid dates, incomplete schema."""
    settings = _make_settings(tmp_path)

    # 1. Contradictory data + SQL failure on second step + invalid date range + incomplete schema
    understanding = ProblemUnderstanding(
        business_objective="Audit Q3 revenue discrepancy [SYNTHETIC]",
        problem_category="revenue_decline",
        time_periods=["2026-10 to 2026-07"],  # invalid inverted date range
        data_requirements=["missing_erp_ledger"],
    )
    plan = InvestigationPlan(
        main_question="Audit revenue",
        subquestions=["Check report", "Check payouts", "Check missing ERP"],
        hypotheses=[
            InvestigationHypothesis(
                hypothesis_id="H1",
                statement="Incorrect hypothesis: numbers match 100%.",
                required_evidence="Matching SQL and PDF totals",
            )
        ],
        planned_steps=[
            InvestigationStepPlan(step_id="S1", subquestion="Docs", source_type="documents", query_text="Q3 revenue"),
            InvestigationStepPlan(step_id="S2", subquestion="SQL", source_type="sql", query_text="Total revenue"),
            InvestigationStepPlan(step_id="S3", subquestion="ERP", source_type="sql", query_text="ERP ledger"),
        ],
    )

    sql_calls = {"n": 0}

    def flaky_sql(q, cfg):
        sql_calls["n"] += 1
        if sql_calls["n"] == 1:
            return SqlQueryOutput(
                status="ok",
                question=q,
                sql="SELECT revenue FROM biz.partial_table",
                table_names=["biz.partial_table"],
                columns=["revenue"],
                rows=[{"revenue": 400000.0}],
                row_count=1,
            )
        return SqlQueryOutput(status="error", question=q, error="Table biz.missing_erp_ledger does not exist")

    from src.data_discovery import discover_available_data

    state = run_business_investigation(
        "Audit Q3 revenue discrepancy from 2026-10 to 2026-07 [SYNTHETIC]",
        settings,
        max_iterations=3,
        understanding_llm=FakeStructuredLLM(understanding),
        planner_llm=FakeStructuredLLM(plan),
        report_llm=FakeReportLLM(),
        discovery_fn=lambda pu, cfg: discover_available_data(
            pu,
            cfg,
            doc_stats_fn=lambda c: {"document_count": 1, "chunk_count": 2, "sources": [{"source": "report.pdf"}]},
            schema_fn=lambda c, sample_limit=3: [
                TableSchemaInfo(table_name="partial_table", row_count=0, columns=[("revenue", "double precision")])
            ],
        ),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(
            status="ok",
            query=q,
            chunks=[
                DocumentChunkRecord(
                    chunk_id="r:c0",
                    source="report.pdf",
                    file_type="pdf",
                    page=1,
                    text="Q3 revenue totaled ₹500,000.",
                )
            ],
        ),
        sql_tool_fn=flaky_sql,
    )

    # Invalid date range + incomplete schema + 0-row table detected during discovery
    assert any("Inverted date range" in i for i in state["discovery"].data_quality_issues)
    assert any("0 rows" in i for i in state["discovery"].data_quality_issues)
    assert any("missing_erp_ledger" in g for g in state["discovery"].missing_data_gaps)

    # Contradiction detected (-100,000 diff between 400k SQL and 500k PDF) -> hypothesis cannot be marked supported!
    assert state["analytics"].contradictions
    assert state["plan"].hypotheses[0].status == "inconclusive"

    # Failed tool execution captured cleanly without crashing
    assert any("S3 SQL error" in e for e in state["errors"])


def test_insufficient_evidence_and_llm_fallbacks(tmp_path) -> None:
    """When all tools and LLMs fail or return empty, deterministic 13-section fallback report works."""
    settings = _make_settings(tmp_path)
    state = run_business_investigation(
        "Why did Mars store sales drop? [SYNTHETIC]",
        settings,
        max_iterations=2,
        understanding_llm=FakeStructuredLLM(RuntimeError("503 UNAVAILABLE")),
        planner_llm=FakeStructuredLLM(RuntimeError("429 RESOURCE_EXHAUSTED")),
        report_llm=FakeStructuredLLM(RuntimeError("504 DEADLINE_EXCEEDED")),
        discovery_fn=lambda pu, cfg: DataDiscoverySummary(
            document_count=0,
            chunk_count=0,
            sql_tables=[],
            missing_data_gaps=["No data loaded."],
        ),
    )
    assert "## 1. Executive summary" in state["final_report"]
    assert "## 12. Limitations and unanswered questions" in state["final_report"]
    assert "## 13. Source references" in state["final_report"]
    assert len(state["errors"]) >= 2
