from __future__ import annotations

from types import SimpleNamespace

from src.config import Settings
from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.models import EvidenceItem, SqlAnswerResult
from src.tools import query_business_database, search_documents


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


def test_tool_a_search_documents_wraps_milestone_1_and_handles_malformed_output(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    fake_items = [
        EvidenceItem(
            label="S1",
            source="report.pdf",
            file_type="pdf",
            page=3,
            chunk_index=1,
            start_index=0,
            document_id="doc123",
            score=0.11,
            content="Q3 revenue was ₹500,000.",
        )
    ]

    out = search_documents(
        "Q3 revenue",
        settings,
        vector_store=object(),
        retrieve_fn=lambda q, s, cfg, top_k=None: fake_items,
    )
    assert out.status == "ok"
    assert len(out.chunks) == 1
    assert out.chunks[0].chunk_id == "doc123:c1"
    assert out.chunks[0].page == 3

    bad = search_documents(
        "Q3 revenue",
        settings,
        vector_store=object(),
        retrieve_fn=lambda q, s, cfg, top_k=None: "not-a-list",
    )
    assert bad.status == "error"
    assert "Malformed document retriever output" in (bad.error or "")


def test_tool_b_query_business_database_wraps_milestone_2(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    fake_sql = SqlAnswerResult(
        question="Total Q3 payout?",
        sql="SELECT creator_id, net_inr FROM biz.payouts",
        answer="Total was ₹420,000.",
        columns=["creator_id", "net_inr"],
        rows=[{"creator_id": "CR-208", "net_inr": 420000}],
        row_count=1,
        execution_ms=3.5,
    )

    out = query_business_database(
        "Total Q3 payout?",
        settings,
        sql_qa_fn=lambda q, cfg, schema_tables=None: fake_sql,
    )
    assert out.status == "ok"
    assert out.table_names == ["biz.payouts"]
    assert out.row_count == 1

    malformed = query_business_database(
        "Total?",
        settings,
        sql_qa_fn=lambda q, cfg, schema_tables=None: SimpleNamespace(unexpected=True),
    )
    assert malformed.status == "error"
    assert "Malformed SQL tool output" in (malformed.error or "")


def test_tool_c_analyze_evidence_detects_numeric_conflict(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    doc_out = search_documents(
        "Q3 payout",
        settings,
        vector_store=object(),
        retrieve_fn=lambda q, s, cfg, top_k=None: [
            EvidenceItem(
                label="S1",
                source="summary.pdf",
                file_type="pdf",
                page=1,
                chunk_index=0,
                start_index=0,
                document_id="d1",
                score=0.1,
                content="Q3 payout totaled ₹500,000.",
            )
        ],
    )
    sql_out = query_business_database(
        "Q3 payout",
        settings,
        sql_qa_fn=lambda q, cfg, schema_tables=None: SqlAnswerResult(
            question=q,
            sql="SELECT net_inr FROM biz.payouts",
            answer="Net payout was 420000.",
            columns=["net_inr"],
            rows=[{"net_inr": 420000}],
            row_count=1,
        ),
    )

    records = build_evidence_records(doc_out, sql_out)
    assert [r.evidence_id for r in records] == ["DOC-1", "SQL-1"]

    analysis = analyze_evidence(records, doc_out, sql_out, analysis_goal="Compare payouts")
    assert len(analysis.numeric_comparisons) == 1
    assert analysis.numeric_comparisons[0]["difference"] == -80000.0
    assert analysis.conflicts
