from __future__ import annotations

import json
import re

from src.config import Settings
from src.llm import build_chat_model, invoke_with_fallback, is_transient_capacity_error, message_text
from src.models import SqlAnswerResult, TableSchemaInfo
from src.orchestrator_schemas import SqlGenerationPlan
from src.prompts import (
    SQL_ANSWER_SYSTEM_PROMPT,
    SQL_GENERATION_SYSTEM_PROMPT,
    build_sql_answer_prompt,
    build_sql_generation_prompt,
)
from src.sql_executor import execute_read_only_sql
from src.sql_schema import format_schema_for_prompt, inspect_business_schema

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_sql_generation_json(raw_text: str) -> dict:
    """Parse JSON returned by the NL-to-SQL model, tolerating fences and raw control newlines."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    parsed = None
    last_exc: Exception | None = None
    candidates = [cleaned]
    obj_match = _JSON_OBJECT_RE.search(cleaned)
    if obj_match and obj_match.group(0) != cleaned:
        candidates.append(obj_match.group(0))

    for candidate in candidates:
        for strict_mode in (True, False):
            try:
                parsed = json.loads(candidate, strict=strict_mode)
                break
            except json.JSONDecodeError as exc:
                last_exc = exc
        if parsed is not None:
            break

    if parsed is None:
        raise ValueError(f"Model did not return valid JSON for SQL generation: {last_exc}") from last_exc
    if not isinstance(parsed, dict):
        raise ValueError("SQL generation JSON must be an object.")
    validated = SqlGenerationPlan.model_validate(parsed)
    return validated.model_dump()


def generate_sql_plan(
    messages: list[tuple[str, str]],
    settings: Settings,
    llm=None,
    model_factory=build_chat_model,
) -> tuple[SqlGenerationPlan | None, str | None, str | None]:
    """Generate a validated SqlGenerationPlan preferring Gemini structured output with safe JSON fallback."""
    if llm is not None:
        raw_text, model_used, gen_error = invoke_with_fallback(
            messages,
            settings,
            llm=llm,
            model_factory=model_factory,
        )
        if raw_text is None:
            return None, model_used, gen_error
        try:
            plan_dict = parse_sql_generation_json(raw_text)
            return SqlGenerationPlan.model_validate(plan_dict), model_used, None
        except Exception as exc:
            return None, model_used, str(exc)

    candidate_models = (settings.chat_model, *settings.chat_fallback_models)
    last_err: Exception | None = None
    for model_name in candidate_models:
        try:
            chat_model = model_factory(settings, model_name=model_name)
            structured = chat_model.with_structured_output(SqlGenerationPlan)
            raw_out = structured.invoke(messages)
            if isinstance(raw_out, SqlGenerationPlan):
                return raw_out, model_name, None
            if isinstance(raw_out, dict):
                return SqlGenerationPlan.model_validate(raw_out), model_name, None
            # Some mocks/wrappers return AIMessage text even on with_structured_output
            txt = message_text(getattr(raw_out, "content", raw_out))
            return SqlGenerationPlan.model_validate(parse_sql_generation_json(txt)), model_name, None
        except Exception as exc:
            last_err = exc
            if is_transient_capacity_error(exc):
                continue
            # Try plain JSON generation fallback once on this model before failing over
            try:
                raw_text, used_m, g_err = invoke_with_fallback(
                    messages,
                    settings,
                    model_factory=model_factory,
                )
                if raw_text is not None:
                    plan_dict = parse_sql_generation_json(raw_text)
                    return SqlGenerationPlan.model_validate(plan_dict), used_m or model_name, None
                if g_err:
                    last_err = RuntimeError(g_err)
            except Exception as inner_exc:
                last_err = inner_exc
            break

    return None, None, str(last_err) if last_err else "SQL structured generation failed."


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

    plan_obj, model_used, gen_error = generate_sql_plan(
        gen_messages,
        settings,
        llm=llm,
        model_factory=model_factory,
    )
    if plan_obj is None:
        return SqlAnswerResult(
            question=clean_question,
            sql=None,
            answer=f"Could not generate a valid SQL plan: {gen_error}",
            model_used=model_used,
            error=gen_error,
        )

    can_answer = bool(plan_obj.can_answer)
    candidate_sql = (plan_obj.sql or "").strip()
    reason = plan_obj.reason.strip()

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
