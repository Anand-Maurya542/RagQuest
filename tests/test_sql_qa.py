from __future__ import annotations

from types import SimpleNamespace

from src.config import Settings
from src.models import SqlExecutionResult, TableSchemaInfo
from src.sql_qa import answer_sql_question, parse_sql_generation_json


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
    )


class SequentialFakeLLM:
    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls: list = []

    def invoke(self, messages):
        self.calls.append(messages)
        idx = min(len(self.calls) - 1, len(self.replies) - 1)
        return SimpleNamespace(content=self.replies[idx])


def test_parse_sql_generation_json_strips_fences() -> None:
    raw = '```json\n{"can_answer": true, "sql": "SELECT 1", "reason": "ok"}\n```'
    parsed = parse_sql_generation_json(raw)
    assert parsed["can_answer"] is True
    assert parsed["sql"] == "SELECT 1"


def test_answer_sql_question_empty_schema_skips_llm(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    llm = SequentialFakeLLM(["unused"])
    res = answer_sql_question("Total revenue?", settings, schema_tables=[], llm=llm)
    assert res.schema_empty is True
    assert res.sql is None
    assert llm.calls == []


def test_answer_sql_question_happy_path_and_blocks_unsafe_sql(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    tables = [
        TableSchemaInfo(
            table_name="creator_payouts",
            row_count=2,
            columns=[("creator_name", "text"), ("payout_usd", "double precision"), ("onboarding_passed", "boolean")],
            sample_rows=[{"creator_name": "Rohan Das", "payout_usd": 42000.0, "onboarding_passed": False}],
        )
    ]

    llm = SequentialFakeLLM(
        [
            '{"can_answer": true, "sql": "SELECT creator_name, payout_usd FROM creator_payouts WHERE onboarding_passed = false", "reason": "Matches filter"}',
            "Rohan Das received $42,000 despite failing onboarding.",
        ]
    )

    def fake_execute(sql, cfg, allowed_tables=None):
        assert allowed_tables == {"creator_payouts"}
        return SqlExecutionResult(
            sql=sql,
            columns=["creator_name", "payout_usd"],
            rows=[{"creator_name": "Rohan Das", "payout_usd": 42000.0}],
            row_count=1,
            truncated=False,
            execution_ms=4.2,
        )

    res = answer_sql_question(
        "Which creator received a payout despite failing onboarding?",
        settings,
        schema_tables=tables,
        execute_fn=fake_execute,
        llm=llm,
    )
    assert res.error is None
    assert res.row_count == 1
    assert "Rohan Das" in res.answer
    assert "SELECT creator_name" in (res.sql or "")


def test_answer_sql_question_handles_insufficient_schema(tmp_path) -> None:
    settings = _make_settings(tmp_path)
    tables = [
        TableSchemaInfo(
            table_name="creator_payouts",
            row_count=1,
            columns=[("creator_name", "text")],
        )
    ]
    llm = SequentialFakeLLM(
        ['{"can_answer": false, "sql": null, "reason": "No approver column in creator_payouts."}']
    )
    res = answer_sql_question("Who approved the payout?", settings, schema_tables=tables, llm=llm)
    assert res.sql is None
    assert "No approver column" in res.answer
