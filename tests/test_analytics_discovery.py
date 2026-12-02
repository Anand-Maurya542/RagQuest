from __future__ import annotations

import pytest

from src.analytics import (
    compare_segments,
    compute_pearson_correlation,
    compute_percentage_change,
    compute_period_over_period,
    identify_trend,
    run_deterministic_analytics,
)
from src.config import Settings
from src.data_discovery import (
    detect_invalid_time_periods,
    discover_available_data,
    infer_table_relationships,
)
from src.investigation_schemas import ProblemUnderstanding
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
        data_dir=tmp_path,
    )


def test_deterministic_analytics_math_and_correlations() -> None:
    assert compute_percentage_change(100.0, 80.0) == -20.0
    assert compute_percentage_change(0.0, 50.0) is None
    assert identify_trend([100.0, 90.0, 80.0]) == "decreasing"
    assert identify_trend([10.0, 20.0, 30.0]) == "increasing"

    rows = [
        {"month": "2026-07", "revenue": 1000.0, "churn_rate": 2.0, "tier": "Partner"},
        {"month": "2026-08", "revenue": 800.0, "churn_rate": 4.0, "tier": "Partner"},
        {"month": "2026-09", "revenue": 600.0, "churn_rate": 6.0, "tier": "Affiliate"},
    ]
    pop = compute_period_over_period(rows, "month", "revenue")
    assert pop is not None
    assert pop["trend"] == "decreasing"
    assert pop["overall_delta"] == -400.0
    assert pop["overall_pct_change"] == -40.0

    segs = compare_segments(rows, "tier", "revenue")
    assert segs[0]["segment_value"] == "Partner"
    assert segs[0]["sum"] == 1800.0
    assert segs[0]["share_pct"] == 75.0

    r = compute_pearson_correlation([1000.0, 800.0, 600.0], [2.0, 4.0, 6.0])
    assert r == pytest.approx(-1.0)

    sql_out = SqlQueryOutput(
        status="ok",
        question="Monthly revenue and churn",
        sql="SELECT month, revenue, churn_rate, tier FROM biz.metrics",
        table_names=["biz.metrics"],
        columns=["month", "revenue", "churn_rate", "tier"],
        rows=rows,
        row_count=3,
    )
    doc_out = DocumentSearchOutput(
        status="ok",
        query="Q3 revenue",
        chunks=[
            DocumentChunkRecord(
                chunk_id="d1:c0",
                source="q3.pdf",
                file_type="pdf",
                page=1,
                text="Q3 revenue totaled ₹3,000.",
            )
        ],
    )
    analytics = run_deterministic_analytics([doc_out], [sql_out])
    assert analytics.trends[0]["trend"] == "decreasing"
    assert analytics.correlations[0]["pearson_r"] == pytest.approx(-1.0)
    assert "does not establish causation" in analytics.correlations[0]["note"]
    assert analytics.contradictions  # SQL sum=2400 vs doc 3000


def test_data_discovery_relationships_gaps_and_invalid_dates(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    tables = [
        TableSchemaInfo(
            table_name="creators",
            row_count=10,
            columns=[("creator_id", "text"), ("tier", "text")],
            sample_rows=[{"creator_id": "C1", "tier": "Partner"}],
        ),
        TableSchemaInfo(
            table_name="payouts",
            row_count=0,
            columns=[("payout_id", "text"), ("creator_id", "text"), ("approved_by", "text")],
            sample_rows=[],
        ),
        TableSchemaInfo(
            table_name="employees",
            row_count=5,
            columns=[("emp_id", "text"), ("name", "text")],
            sample_rows=[{"emp_id": "E1", "name": None}],
        ),
    ]
    rels = infer_table_relationships(tables)
    assert any("creator_id" in r for r in rels)
    assert any("payouts.approved_by -> employees.emp_id" in r for r in rels)

    bad_dates = detect_invalid_time_periods(["2026-10 to 2026-07", "2026-13"])
    assert len(bad_dates) == 2

    pu = ProblemUnderstanding(
        business_objective="Investigate invalid dates and missing telemetry",
        problem_category="operational_inefficiency",
        time_periods=["2026-10 to 2026-07"],
        data_requirements=["warehouse_temperature_logs"],
    )
    disc = discover_available_data(
        pu,
        settings,
        doc_stats_fn=lambda cfg: {"document_count": 1, "chunk_count": 5, "sources": [{"source": "guide.pdf"}]},
        schema_fn=lambda cfg, sample_limit=3: tables,
    )
    assert any("0 rows" in issue for issue in disc.data_quality_issues)
    assert any("Inverted date range" in issue for issue in disc.data_quality_issues)
    assert any("warehouse_temperature_logs" in gap for gap in disc.missing_data_gaps)
