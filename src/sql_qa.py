from __future__ import annotations

import json

from src.config import Settings
from src.llm import build_chat_model, invoke_with_fallback
from src.models import SqlAnswerResult, TableSchemaInfo
from src.prompts import (
    SQL_ANSWER_SYSTEM_PROMPT,
    SQL_GENERATION_SYSTEM_PROMPT,
    build_sql_answer_prompt,
    build_sql_generation_prompt,
)
from src.sql_executor import execute_read_only_sql
from src.sql_schema import format_schema_for_prompt, inspect_business_schema


def parse_sql_generation_json(raw_text: str) -> dict:
    """Parse JSON returned by the NL-to-SQL model, stripping optional markdown fences."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Model did not return valid JSON for SQL generation: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("SQL generation JSON must be an object.")
    return parsed


def answer_sql_question(
    question: str,
    settings: Settings,
    schema_tables: list[TableSchemaInfo] | None = None,
    execute_fn=execute_read_only_sql,
    llm=None,
    model_factory=build_chat_model,
) -> SqlAnswerResult:
    """Inspect business schema, generate & validate read-only SQL, run it, and synthesize answer."""
    clean_question = question.strip()
    if not clean_question:
        raise ValueError("Please enter a question.")

    tables = schema_tables if schema_tables is not None else inspect_business_schema(settings)
    if not tables:
        return SqlAnswerResult(
            question=clean_question,
            sql=None,
            answer=(
                "No structured CSV or Excel tables are currently loaded. "
                "Upload or load structured files first in the Structured Data tab."
            ),
            schema_empty=True,
        )

    schema_text = format_schema_for_prompt(tables, settings.sql_schema_name)
    gen_messages = [
        ("system", SQL_GENERATION_SYSTEM_PROMPT),
        ("human", build_sql_generation_prompt(clean_question, schema_text, settings.max_sql_rows)),
    ]

    raw_plan, model_used, gen_error = invoke_with_fallback(
        gen_messages,
        settings,
        llm=llm,
        model_factory=model_factory,
    )
    if raw_plan is None:
        return SqlAnswerResult(
            question=clean_question,
            sql=None,
            answer="Could not generate a SQL query because the chat model is temporarily unavailable.",
            error=gen_error,
        )

    try:
        plan = parse_sql_generation_json(raw_plan)
    except ValueError as exc:
        return SqlAnswerResult(
            question=clean_question,
            sql=None,
            answer=f"SQL generation returned an unparseable response: {exc}",
            model_used=model_used,
            error=str(exc),
        )

    can_answer = bool(plan.get("can_answer"))
    candidate_sql = (plan.get("sql") or "").strip() if plan.get("sql") else ""
    reason = str(plan.get("reason") or "").strip()

    if not can_answer or not candidate_sql:
        return SqlAnswerResult(
            question=clean_question,
            sql=None,
            answer=reason or "The loaded structured tables do not contain enough columns to answer this question.",
            model_used=model_used,
        )

    allowed_tables = {t.table_name for t in tables}
    try:
        exec_res = execute_fn(candidate_sql, settings, allowed_tables=allowed_tables)
    except Exception as exc:
        return SqlAnswerResult(
            question=clean_question,
            sql=candidate_sql,
            answer=f"The generated SQL query could not be executed safely: {exc}",
            model_used=model_used,
            error=str(exc),
        )

    synth_messages = [
        ("system", SQL_ANSWER_SYSTEM_PROMPT),
        (
            "human",
            build_sql_answer_prompt(
                clean_question,
                exec_res.sql,
                exec_res.columns,
                exec_res.rows,
                exec_res.row_count,
                exec_res.truncated,
            ),
        ),
    ]
    answer_text, synth_model, synth_error = invoke_with_fallback(
        synth_messages,
        settings,
        llm=llm,
        model_factory=model_factory,
    )

    if answer_text is None:
        return SqlAnswerResult(
            question=clean_question,
            sql=exec_res.sql,
            answer=(
                f"Executed SQL successfully ({exec_res.row_count} row(s)), "
                "but Gemini could not summarize the result right now. See the table below."
            ),
            columns=exec_res.columns,
            rows=exec_res.rows,
            row_count=exec_res.row_count,
            truncated=exec_res.truncated,
            execution_ms=exec_res.execution_ms,
            model_used=model_used,
            error=synth_error,
        )

    return SqlAnswerResult(
        question=clean_question,
        sql=exec_res.sql,
        answer=answer_text,
        columns=exec_res.columns,
        rows=exec_res.rows,
        row_count=exec_res.row_count,
        truncated=exec_res.truncated,
        execution_ms=exec_res.execution_ms,
        model_used=synth_model or model_used,
    )
