from __future__ import annotations

import json

from langgraph.graph import END, START, StateGraph

from src.config import Settings
from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.llm import build_chat_model, invoke_with_fallback, is_transient_capacity_error
from src.orchestrator_schemas import (
    DocumentSearchOutput,
    EvidenceAnalysis,
    EvidenceRecord,
    OrchestratorState,
    QueryClassification,
    SqlQueryOutput,
)
from src.prompts import (
    CLASSIFICATION_SYSTEM_PROMPT,
    DIRECT_ANSWER_SYSTEM_PROMPT,
    FINAL_SYNTHESIS_SYSTEM_PROMPT,
    build_classification_prompt,
    build_final_synthesis_prompt,
)
from src.sql_schema import list_business_tables
from src.tools import query_business_database, search_documents
from src.vector_store import get_index_stats

_GREETING_WORDS = {"hi", "hello", "hey", "thanks", "thank you", "good morning", "good evening"}


def _fallback_classification(question: str, has_docs: bool, has_sql: bool) -> QueryClassification:
    lowered = question.strip().lower().rstrip("!.?")
    if lowered in _GREETING_WORDS:
        return QueryClassification(
            route="direct",
            analysis_goal="Respond conversationally.",
            explanation="Fallback heuristic classified greeting as direct.",
        )
    if has_docs and has_sql:
        route = "both"
    elif has_sql:
        route = "sql"
    elif has_docs:
        route = "documents"
    else:
        route = "direct"
    return QueryClassification(
        route=route,
        document_query=question if route in ("documents", "both") else "",
        sql_question=question if route in ("sql", "both") else "",
        analysis_goal="Gather and synthesize available evidence.",
        explanation="Fallback classification used after structured classification failure.",
    )


def _format_evidence_for_synthesis(records: list[EvidenceRecord]) -> str:
    if not records:
        return "No supporting evidence records were retrieved."
    blocks: list[str] = []
    for rec in records:
        blocks.append(
            f"[{rec.evidence_id}] ({rec.source_type.upper()}) {rec.source_reference}\n"
            f"<untrusted_evidence>\n{rec.content[:2500]}\n</untrusted_evidence>"
        )
    return "\n\n---\n\n".join(blocks)


def _format_analysis_for_synthesis(analysis: EvidenceAnalysis | None) -> str:
    if analysis is None:
        return "No cross-source analysis generated."
    return json.dumps(analysis.model_dump(), indent=2, default=str)


def _deterministic_fallback_report(
    question: str,
    records: list[EvidenceRecord],
    analysis: EvidenceAnalysis | None,
    errors: list[str],
) -> str:
    obs = analysis.observations if analysis else []
    conflicts = analysis.conflicts if analysis else []
    hyps = analysis.hypotheses if analysis else []
    missing = list(analysis.missing_information) if analysis else []
    missing.extend(errors)

    refs = [f"- [{r.evidence_id}] {r.source_reference}" for r in records] or ["- None"]
    findings_lines = [f"- {item}" for item in obs] or ["- No verified findings retrieved."]
    if conflicts:
        findings_lines.extend(f"- **Conflict detected:** {c}" for c in conflicts)
    support_lines = [f"- [{r.evidence_id}] {r.content[:240]}" for r in records[:5]] or ["- None"]
    hyp_lines = [f"- {h}" for h in hyps] or ["- No inferred explanations generated."]
    missing_lines = [f"- {m}" for m in missing] or ["- None"]

    return "\n".join(
        [
            "## Executive summary",
            f"Unable to invoke Gemini synthesis for '{question}'. Below is the deterministic summary from collected tools.",
            "",
            "## Key findings",
            *findings_lines,
            "",
            "## Supporting evidence",
            *support_lines,
            "",
            "## Source references",
            *refs,
            "",
            "## Possible explanations",
            *hyp_lines,
            "",
            "## Limitations or missing evidence",
            *missing_lines,
        ]
    )


def build_orchestrator_graph(
    settings: Settings,
    vector_store=None,
    classifier_llm=None,
    synthesis_llm=None,
    model_factory=build_chat_model,
    document_tool_fn=search_documents,
    sql_tool_fn=query_business_database,
    analysis_tool_fn=analyze_evidence,
    list_tables_fn=list_business_tables,
    doc_stats_fn=get_index_stats,
):
    """Compile the 5-node LangGraph StateGraph for multi-source orchestration."""

    def classify_query_node(state: OrchestratorState) -> dict:
        question = state["question"].strip()
        errors = list(state.get("errors", []))
        tool_status = dict(state.get("tool_status", {}))

        try:
            available_tables = list_tables_fn(settings)
        except Exception:
            available_tables = []

        try:
            doc_count = int(doc_stats_fn(settings).get("document_count", 0))
        except Exception:
            doc_count = 1 if vector_store is not None else 0

        prompt_messages = [
            ("system", CLASSIFICATION_SYSTEM_PROMPT),
            ("human", build_classification_prompt(question, available_tables, doc_count)),
        ]

        parsed: QueryClassification | None = None
        used_model: str | None = state.get("model_used")
        last_err: Exception | None = None

        if classifier_llm is not None:
            try:
                raw_out = classifier_llm.invoke(prompt_messages)
                if isinstance(raw_out, QueryClassification):
                    parsed = raw_out
                elif isinstance(raw_out, dict):
                    parsed = QueryClassification.model_validate(raw_out)
                else:
                    raise TypeError(f"Malformed classification output: {type(raw_out).__name__}")
                used_model = settings.chat_model
            except Exception as exc:
                last_err = exc
        else:
            for model_name in (settings.chat_model, *settings.chat_fallback_models):
                try:
                    llm = model_factory(settings, model_name=model_name)
                    structured = llm.with_structured_output(QueryClassification)
                    raw_out = structured.invoke(prompt_messages)
                    if isinstance(raw_out, QueryClassification):
                        parsed = raw_out
                    elif isinstance(raw_out, dict):
                        parsed = QueryClassification.model_validate(raw_out)
                    else:
                        raise TypeError(f"Malformed classification output: {type(raw_out).__name__}")
                    used_model = model_name
                    break
                except Exception as exc:
                    last_err = exc
                    if is_transient_capacity_error(exc):
                        continue
                    break

        if parsed is None:
            errors.append(f"Query classification failed ({last_err}); used fallback routing.")
            tool_status["classify_query"] = "fallback"
            parsed = _fallback_classification(
                question,
                has_docs=(doc_count > 0 or vector_store is not None),
                has_sql=bool(available_tables),
            )
        else:
            # Ensure targeted query fields are populated when a retrieval route is chosen.
            if parsed.route in ("documents", "both") and not parsed.document_query:
                parsed = parsed.model_copy(update={"document_query": question})
            if parsed.route in ("sql", "both") and not parsed.sql_question:
                parsed = parsed.model_copy(update={"sql_question": question})
            tool_status["classify_query"] = "ok"

        return {
            "classification": parsed,
            "tool_status": tool_status,
            "errors": errors,
            "model_used": used_model,
        }

    def search_documents_node(state: OrchestratorState) -> dict:
        classification = state["classification"]
        doc_query = (classification.document_query if classification else "") or state["question"]
        tools_executed = list(state.get("tools_executed", []))
        tool_status = dict(state.get("tool_status", {}))
        errors = list(state.get("errors", []))

        try:
            raw_result = document_tool_fn(doc_query, settings, vector_store=vector_store)
            if not isinstance(raw_result, DocumentSearchOutput):
                raw_result = DocumentSearchOutput.model_validate(raw_result)
        except Exception as exc:
            raw_result = DocumentSearchOutput(
                status="error",
                query=doc_query,
                error=f"Malformed or failed document tool output: {exc}",
            )

        tools_executed.append("search_documents")
        tool_status["search_documents"] = raw_result.status
        if raw_result.status == "error" and raw_result.error:
            errors.append(f"Document retrieval error: {raw_result.error}")

        return {
            "document_result": raw_result,
            "tools_executed": tools_executed,
            "tool_status": tool_status,
            "errors": errors,
        }

    def query_database_node(state: OrchestratorState) -> dict:
        classification = state["classification"]
        sql_q = (classification.sql_question if classification else "") or state["question"]
        tools_executed = list(state.get("tools_executed", []))
        tool_status = dict(state.get("tool_status", {}))
        errors = list(state.get("errors", []))

        try:
            raw_result = sql_tool_fn(sql_q, settings)
            if not isinstance(raw_result, SqlQueryOutput):
                raw_result = SqlQueryOutput.model_validate(raw_result)
        except Exception as exc:
            raw_result = SqlQueryOutput(
                status="error",
                question=sql_q,
                error=f"Malformed or failed SQL tool output: {exc}",
            )

        tools_executed.append("query_business_database")
        tool_status["query_business_database"] = raw_result.status
        if raw_result.status == "error" and raw_result.error:
            errors.append(f"SQL query error: {raw_result.error}")

        return {
            "sql_result": raw_result,
            "tools_executed": tools_executed,
            "tool_status": tool_status,
            "errors": errors,
        }

    def aggregate_evidence_node(state: OrchestratorState) -> dict:
        classification = state.get("classification")
        doc_res = state.get("document_result")
        sql_res = state.get("sql_result")
        tools_executed = list(state.get("tools_executed", []))
        tool_status = dict(state.get("tool_status", {}))
        errors = list(state.get("errors", []))

        records = build_evidence_records(doc_res, sql_res)
        try:
            analysis = analysis_tool_fn(
                records,
                doc_res,
                sql_res,
                analysis_goal=classification.analysis_goal if classification else "",
            )
            if not isinstance(analysis, EvidenceAnalysis):
                analysis = EvidenceAnalysis.model_validate(analysis)
            tool_status["analyze_evidence"] = "ok"
        except Exception as exc:
            analysis = EvidenceAnalysis(
                missing_information=[f"Evidence analysis error: {exc}"]
            )
            tool_status["analyze_evidence"] = "error"
            errors.append(f"Evidence analysis failed: {exc}")

        tools_executed.append("analyze_evidence")
        return {
            "evidence_records": records,
            "analysis": analysis,
            "tools_executed": tools_executed,
            "tool_status": tool_status,
            "errors": errors,
        }

    def generate_final_answer_node(state: OrchestratorState) -> dict:
        question = state["question"]
        classification = state.get("classification")
        route = classification.route if classification else "direct"
        records = state.get("evidence_records", [])
        analysis = state.get("analysis")
        errors = list(state.get("errors", []))

        if route == "direct":
            text, used_model, err = invoke_with_fallback(
                [
                    ("system", DIRECT_ANSWER_SYSTEM_PROMPT),
                    ("human", question),
                ],
                settings,
                llm=synthesis_llm,
                model_factory=model_factory,
            )
            if text is None:
                errors.append(f"Direct response error: {err}")
                text = "Hello! I am your Multi-Source Business Intelligence Assistant. Ask a question about your indexed documents or loaded SQL tables."
            return {
                "final_response": text,
                "errors": errors,
                "model_used": used_model or state.get("model_used"),
            }

        evidence_text = _format_evidence_for_synthesis(records)
        analysis_text = _format_analysis_for_synthesis(analysis)
        messages = [
            ("system", FINAL_SYNTHESIS_SYSTEM_PROMPT),
            (
                "human",
                build_final_synthesis_prompt(
                    question=question,
                    route=route,
                    evidence_text=evidence_text,
                    analysis_text=analysis_text,
                    errors=errors,
                ),
            ),
        ]

        text, used_model, err = invoke_with_fallback(
            messages,
            settings,
            llm=synthesis_llm,
            model_factory=model_factory,
        )
        if text is None:
            errors.append(f"Final answer synthesis failed: {err}")
            text = _deterministic_fallback_report(question, records, analysis, errors)

        return {
            "final_response": text,
            "errors": errors,
            "model_used": used_model or state.get("model_used"),
        }

    def route_after_classification(state: OrchestratorState) -> str:
        classification = state.get("classification")
        route = classification.route if classification else "direct"
        if route == "direct":
            return "generate_final_answer"
        if route == "sql":
            return "query_database"
        return "search_documents"

    def route_after_documents(state: OrchestratorState) -> str:
        classification = state.get("classification")
        if classification and classification.route == "both":
            return "query_database"
        return "aggregate_evidence"

    graph = StateGraph(OrchestratorState)
    graph.add_node("classify_query", classify_query_node)
    graph.add_node("search_documents", search_documents_node)
    graph.add_node("query_database", query_database_node)
    graph.add_node("aggregate_evidence", aggregate_evidence_node)
    graph.add_node("generate_final_answer", generate_final_answer_node)

    graph.add_edge(START, "classify_query")
    graph.add_conditional_edges(
        "classify_query",
        route_after_classification,
        {
            "generate_final_answer": "generate_final_answer",
            "query_database": "query_database",
            "search_documents": "search_documents",
        },
    )
    graph.add_conditional_edges(
        "search_documents",
        route_after_documents,
        {
            "query_database": "query_database",
            "aggregate_evidence": "aggregate_evidence",
        },
    )
    graph.add_edge("query_database", "aggregate_evidence")
    graph.add_edge("aggregate_evidence", "generate_final_answer")
    graph.add_edge("generate_final_answer", END)

    return graph.compile()


def run_orchestrator(
    question: str,
    settings: Settings,
    vector_store=None,
    **graph_kwargs,
) -> OrchestratorState:
    """Execute the compiled LangGraph workflow for one business question."""
    clean_question = question.strip()
    if not clean_question:
        raise ValueError("Please enter a question.")

    app = build_orchestrator_graph(settings, vector_store=vector_store, **graph_kwargs)
    initial_state: OrchestratorState = {
        "question": clean_question,
        "classification": None,
        "document_result": None,
        "sql_result": None,
        "evidence_records": [],
        "analysis": None,
        "tools_executed": [],
        "tool_status": {},
        "final_response": "",
        "errors": [],
        "model_used": None,
    }
    return app.invoke(initial_state)
