from __future__ import annotations

from types import SimpleNamespace

from src.config import Settings
from src.orchestrator import run_orchestrator
from src.orchestrator_schemas import (
    DocumentChunkRecord,
    DocumentSearchOutput,
    QueryClassification,
    SqlQueryOutput,
)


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


class FakeClassifier:
    def __init__(self, output) -> None:
        self.output = output

    def invoke(self, messages):
        if isinstance(self.output, Exception):
            raise self.output
        return self.output


class FakeSynthesizer:
    def __init__(self, reply: str = "## Executive summary\nVerified reply.") -> None:
        self.reply = reply
        self.prompts: list = []

    def invoke(self, messages):
        self.prompts.append(messages)
        return SimpleNamespace(content=self.reply)


def _doc_ok(text: str = "Policy requires KYC VERIFIED before payout.") -> DocumentSearchOutput:
    return DocumentSearchOutput(
        status="ok",
        query="kyc policy",
        chunks=[
            DocumentChunkRecord(
                chunk_id="doc1:c0",
                source="policy.pdf",
                file_type="pdf",
                page=2,
                chunk_index=0,
                score=0.1,
                text=text,
            )
        ],
    )


def _sql_ok(net_inr: float = 420000.0) -> SqlQueryOutput:
    return SqlQueryOutput(
        status="ok",
        question="payouts",
        sql="SELECT creator_id, net_inr FROM biz.payouts",
        table_names=["biz.payouts"],
        columns=["creator_id", "net_inr"],
        rows=[{"creator_id": "CR-208", "net_inr": net_inr}],
        row_count=1,
        execution_ms=4.0,
        supporting_summary=f"CR-208 received {net_inr}.",
    )


def test_1_document_only_route(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    synth = FakeSynthesizer()
    state = run_orchestrator(
        "Summarize the monetization policy.",
        settings,
        classifier_llm=FakeClassifier(
            QueryClassification(
                route="documents",
                document_query="monetization policy",
                explanation="Policy question.",
            )
        ),
        synthesis_llm=synth,
        document_tool_fn=lambda q, cfg, vector_store=None: _doc_ok(),
        sql_tool_fn=lambda q, cfg: (_ for _ in ()).throw(AssertionError("SQL should not run")),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["classification"].route == "documents"
    assert state["tools_executed"] == ["search_documents", "analyze_evidence"]
    assert state["sql_result"] is None
    assert len(state["evidence_records"]) == 1
    assert state["evidence_records"][0].evidence_id == "DOC-1"


def test_2_sql_only_route(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    synth = FakeSynthesizer()
    state = run_orchestrator(
        "What was the Q3 payout for CR-208?",
        settings,
        classifier_llm=FakeClassifier(
            QueryClassification(route="sql", sql_question="Q3 payout for CR-208")
        ),
        synthesis_llm=synth,
        document_tool_fn=lambda q, cfg, vector_store=None: (_ for _ in ()).throw(AssertionError("Docs should not run")),
        sql_tool_fn=lambda q, cfg: _sql_ok(),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["classification"].route == "sql"
    assert state["tools_executed"] == ["query_business_database", "analyze_evidence"]
    assert state["document_result"] is None
    assert state["evidence_records"][0].evidence_id == "SQL-1"


def test_3_both_sources_sequential_route(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    order: list[str] = []

    def doc_fn(q, cfg, vector_store=None):
        order.append("doc")
        return _doc_ok()

    def sql_fn(q, cfg):
        order.append("sql")
        return _sql_ok()

    state = run_orchestrator(
        "Why was CR-208 paid despite onboarding rules?",
        settings,
        classifier_llm=FakeClassifier(
            QueryClassification(
                route="both",
                document_query="onboarding rules",
                sql_question="CR-208 payout",
                analysis_goal="Compare policy against payout",
            )
        ),
        synthesis_llm=FakeSynthesizer(),
        document_tool_fn=doc_fn,
        sql_tool_fn=sql_fn,
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert order == ["doc", "sql"]
    assert state["tools_executed"] == ["search_documents", "query_business_database", "analyze_evidence"]
    assert [r.evidence_id for r in state["evidence_records"]] == ["DOC-1", "SQL-1"]


def test_4_direct_conversational_route_skips_tools(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    state = run_orchestrator(
        "Hello!",
        settings,
        classifier_llm=FakeClassifier(QueryClassification(route="direct", explanation="Greeting")),
        synthesis_llm=FakeSynthesizer("Hello! Ask me about documents or SQL tables."),
        document_tool_fn=lambda q, cfg, vector_store=None: (_ for _ in ()).throw(AssertionError("No docs")),
        sql_tool_fn=lambda q, cfg: (_ for _ in ()).throw(AssertionError("No sql")),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["tools_executed"] == []
    assert "Hello!" in state["final_response"]


def test_5_missing_evidence_handled_explicitly(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    synth = FakeSynthesizer()
    state = run_orchestrator(
        "What is the Mars office revenue?",
        settings,
        classifier_llm=FakeClassifier(QueryClassification(route="both")),
        synthesis_llm=synth,
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(status="empty", query=q),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(status="no_rows", question=q, sql="SELECT 1 FROM biz.payouts WHERE 1=0"),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["tool_status"]["search_documents"] == "empty"
    assert state["tool_status"]["query_business_database"] == "no_rows"
    assert len(state["analysis"].missing_information) >= 2


def test_6_contradictory_doc_and_sql_flagged_as_conflict(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    synth = FakeSynthesizer()
    state = run_orchestrator(
        "Compare Q3 payout report vs database.",
        settings,
        classifier_llm=FakeClassifier(QueryClassification(route="both")),
        synthesis_llm=synth,
        document_tool_fn=lambda q, cfg, vector_store=None: _doc_ok("Q3 net payout totaled ₹500,000."),
        sql_tool_fn=lambda q, cfg: _sql_ok(net_inr=420000.0),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["analysis"].conflicts
    assert any("-80000" in c for c in state["analysis"].conflicts)
    assert "Numeric difference" in synth.prompts[0][1][1]


def test_7_sql_tool_failure_preserves_document_evidence(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    state = run_orchestrator(
        "Compare policy and payout.",
        settings,
        classifier_llm=FakeClassifier(QueryClassification(route="both")),
        synthesis_llm=FakeSynthesizer(),
        document_tool_fn=lambda q, cfg, vector_store=None: _doc_ok(),
        sql_tool_fn=lambda q, cfg: SqlQueryOutput(status="error", question=q, error="Database timeout"),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["tool_status"]["query_business_database"] == "error"
    assert any("Database timeout" in e for e in state["errors"])
    assert [r.evidence_id for r in state["evidence_records"]] == ["DOC-1"]


def test_8_document_retrieval_failure_preserves_sql_evidence(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    state = run_orchestrator(
        "Compare policy and payout.",
        settings,
        classifier_llm=FakeClassifier(QueryClassification(route="both")),
        synthesis_llm=FakeSynthesizer(),
        document_tool_fn=lambda q, cfg, vector_store=None: DocumentSearchOutput(
            status="error", query=q, error="pgvector unavailable"
        ),
        sql_tool_fn=lambda q, cfg: _sql_ok(),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["tool_status"]["search_documents"] == "error"
    assert any("pgvector unavailable" in e for e in state["errors"])
    assert [r.evidence_id for r in state["evidence_records"]] == ["SQL-1"]


def test_9_gemini_classification_failure_uses_safe_fallback(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    state = run_orchestrator(
        "Check Q3 payouts",
        settings,
        classifier_llm=FakeClassifier(RuntimeError("503 UNAVAILABLE")),
        synthesis_llm=FakeSynthesizer(),
        document_tool_fn=lambda q, cfg, vector_store=None: _doc_ok(),
        sql_tool_fn=lambda q, cfg: _sql_ok(),
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["tool_status"]["classify_query"] == "fallback"
    assert state["classification"].route == "both"
    assert any("Query classification failed" in e for e in state["errors"])


def test_10_malformed_tool_output_handled_gracefully(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    state = run_orchestrator(
        "Check both tools",
        settings,
        classifier_llm=FakeClassifier(QueryClassification(route="both")),
        synthesis_llm=FakeSynthesizer(),
        document_tool_fn=lambda q, cfg, vector_store=None: {"unexpected": 123},
        sql_tool_fn=lambda q, cfg: "not-a-sql-output",
        list_tables_fn=lambda cfg: ["payouts"],
        doc_stats_fn=lambda cfg: {"document_count": 5},
    )
    assert state["tool_status"]["search_documents"] == "error"
    assert state["tool_status"]["query_business_database"] == "error"
    assert len(state["errors"]) == 2
    assert state["final_response"]
