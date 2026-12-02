from __future__ import annotations

import json
import re

from langgraph.graph import END, START, StateGraph

from src.comms_logs import get_five_source_availability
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
from src.tools import (
    query_business_database,
    search_documents,
    search_emails_tool,
    search_logs_tool,
    search_slack_tool,
)
from src.vector_store import get_index_stats

_GREETING_WORDS = {"hi", "hello", "hey", "thanks", "thank you", "good morning", "good evening"}
_COMMS_LOG_TOOLS = ("logs", "emails", "slack")
_LEAD_TOKEN_RE = re.compile(
    r"\b(?:CR|PAY|EMP|AG|STR|OVR|TXN|VWR|EM|SL)-\d+\b|"
    r"\bINC-\d{4}-\d{3,4}\b|"
    r"(?:s3://)?\b(mwi-[a-z0-9-]+)\b|"
    r"\b[a-zA-Z0-9_.-]+\.(?:tar\.gz|csv|pdf|log|json)\b",
    re.IGNORECASE,
)


def _extract_orchestrator_leads(
    doc_res: DocumentSearchOutput | None,
    sql_res: SqlQueryOutput | None,
    extra_records: list[EvidenceRecord] | None = None,
) -> str:
    """Dynamically extract IDs, buckets, handles, and filenames from prior steps to sharpen downstream search."""
    texts: list[str] = []
    if doc_res:
        texts.extend(c.text for c in doc_res.chunks[:5])
    if sql_res:
        if sql_res.supporting_summary:
            texts.append(sql_res.supporting_summary)
        for row in (sql_res.rows or [])[:15]:
            for k, v in row.items():
                if v is not None:
                    texts.append(str(v))
    for r in (extra_records or [])[:15]:
        texts.append(r.content[:800])

    found: list[str] = []
    seen: set[str] = set()
    for txt in texts:
        for m in _LEAD_TOKEN_RE.finditer(txt):
            tok = m.group(1) or m.group(0)
            tok = tok.strip(".,:;()[]'\"")
            low = tok.lower()
            if len(tok) < 3 or low in seen:
                continue
            seen.add(low)
            found.append(tok)
            if len(found) >= 12:
                return " ".join(found)
    # Also include non-ID human handles/names present in concise SQL rows (e.g., AetherStream, Priya Sharma)
    if sql_res and sql_res.rows:
        for row in sql_res.rows[:8]:
            for col in ("handle", "name", "creator_name"):
                val = str(row.get(col) or "").strip()
                if val and val.lower() not in seen and len(found) < 14:
                    seen.add(val.lower())
                    found.append(val)
    return " ".join(found)


def _resolve_selected_tools(
    classification: QueryClassification | None,
    enabled_sources: list[str] | None = None,
) -> list[str]:
    if classification is None or classification.route == "direct":
        return []
    if classification.selected_tools:
        tools = list(dict.fromkeys(classification.selected_tools))
    else:
        route_map = {
            "documents": ["documents"],
            "sql": ["sql"],
            "logs": ["logs"],
            "emails": ["emails"],
            "slack": ["slack"],
            "both": ["documents", "sql"],
            "multi": ["documents", "sql", "logs", "emails", "slack"],
        }
        tools = route_map.get(classification.route, [])
    if enabled_sources is not None:
        allowed = set(enabled_sources)
        tools = [t for t in tools if t in allowed]
    return tools


def _fallback_classification(
    question: str,
    has_docs: bool,
    has_sql: bool,
    has_logs: bool = False,
    has_emails: bool = False,
    has_slack: bool = False,
) -> QueryClassification:
    lowered = question.strip().lower().rstrip("!.?")
    if lowered in _GREETING_WORDS:
        return QueryClassification(
            route="direct",
            analysis_goal="Respond conversationally.",
            explanation="Fallback heuristic classified greeting as direct.",
        )

    matched: list[str] = []
    if has_logs and any(
        k in lowered
        for k in (
            "log", "rtmp", "acl", "gateway", "ingest", "infra", "error rate", "latency",
            "bucket", "s3", "pii", "sdk", "exposure", "breach", "unauthorized", "incident", "audit",
        )
    ):
        matched.append("logs")
    if has_emails and any(
        k in lowered
        for k in (
            "email", "mail", "inbox", "attachment", "dmca", "vendor", "bank",
            "approved", "approve", "exception", "onboarding", "kyc", "payout", "exposure", "pii", "sdk", "bucket",
        )
    ):
        matched.append("emails")
    if has_slack and any(
        k in lowered
        for k in (
            "slack", "thread", "war-room", "channel", "#",
            "approved", "approve", "exception", "onboarding", "kyc", "payout", "exposure", "pii", "sdk", "bucket",
        )
    ):
        matched.append("slack")

    if matched:
        if has_docs:
            matched.append("documents")
        if has_sql:
            matched.append("sql")
        matched = list(dict.fromkeys(matched))
        route = matched[0] if len(matched) == 1 else "multi"
        return QueryClassification(
            route=route,
            selected_tools=matched,
            document_query=question if "documents" in matched else "",
            sql_question=question if "sql" in matched else "",
            comms_logs_query=question,
            analysis_goal="Gather and synthesize multi-source evidence.",
            explanation="Fallback heuristic matched logs/emails/Slack keywords.",
        )

    if has_docs and has_sql:
        route = "both"
    elif has_sql:
        route = "sql"
    elif has_docs:
        route = "documents"
    elif has_logs or has_emails or has_slack:
        tools = [t for t, ok in (("logs", has_logs), ("emails", has_emails), ("slack", has_slack)) if ok]
        return QueryClassification(
            route=tools[0] if len(tools) == 1 else "multi",
            selected_tools=tools,
            comms_logs_query=question,
            analysis_goal="Gather available operational evidence.",
            explanation="Fallback classification selected available logs/comms sources.",
        )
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
        ts_line = f"UTC Timestamp: {rec.timestamp_utc}\n" if rec.timestamp_utc else ""
        blocks.append(
            f"[{rec.evidence_id}] ({rec.source_type.upper()}) {rec.source_reference}\n"
            f"{ts_line}"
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

    source_group_labels = (
        ("document", "Policy & Financial Docs"),
        ("sql", "SQLite Database"),
        ("log", "Operational Logs"),
        ("email", "Emails"),
        ("slack", "Slack Logs"),
    )
    support_lines: list[str] = []
    for stype, heading in source_group_labels:
        typed = [r for r in records if r.source_type == stype]
        if typed:
            joined = "; ".join(f"{r.source_reference} ({' '.join(r.content.split())[:140]})" for r in typed[:4])
            support_lines.append(f"- **{heading}:** {joined}")
    if not support_lines:
        support_lines = ["- None"]

    hyp_lines = [f"- {h}" for h in hyps] or ["- No inferred explanations generated."]
    missing_lines = [f"- {m}" for m in missing] or ["- None"]

    return "\n".join(
        [
            "## Executive summary",
            *findings_lines[:3],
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
    logs_tool_fn=search_logs_tool,
    emails_tool_fn=search_emails_tool,
    slack_tool_fn=search_slack_tool,
    analysis_tool_fn=analyze_evidence,
    list_tables_fn=list_business_tables,
    doc_stats_fn=get_index_stats,
    enabled_sources: list[str] | None = None,
):
    """Compile the multi-source LangGraph StateGraph across documents, SQLite/SQL, logs, emails, and Slack."""

    def classify_query_node(state: OrchestratorState) -> dict:
        question = state["question"].strip()
        errors = list(state.get("errors", []))
        tool_status = dict(state.get("tool_status", {}))

        try:
            avail = get_five_source_availability(settings)
        except Exception:
            avail = {}

        try:
            available_tables = list_tables_fn(settings)
        except Exception:
            available_tables = []

        if not available_tables and avail.get("sqlite", {}).get("available"):
            available_tables = list(avail["sqlite"].get("table_names", []))

        try:
            doc_count = int(doc_stats_fn(settings).get("document_count", 0))
        except Exception:
            doc_count = 1 if vector_store is not None else int(avail.get("documents", {}).get("files_in_folder", 0))

        logs_info = avail.get("logs", {})
        emails_info = avail.get("emails", {})
        slack_info = avail.get("slack", {})
        has_logs = bool(logs_info.get("available"))
        has_emails = bool(emails_info.get("available"))
        has_slack = bool(slack_info.get("available"))
        extra_summary = (
            f"- Operational Logs: {logs_info.get('records', 0)} records across {logs_info.get('files', 0)} file(s)\n"
            f"- Emails: {emails_info.get('emails', 0)} messages (+ {emails_info.get('attachments', 0)} attachments)\n"
            f"- Slack: {slack_info.get('messages', 0)} messages across {slack_info.get('channels', 0)} channels"
        )

        prompt_messages = [
            ("system", CLASSIFICATION_SYSTEM_PROMPT),
            (
                "human",
                build_classification_prompt(
                    question,
                    available_tables,
                    doc_count,
                    extra_sources_summary=extra_summary,
                ),
            ),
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
                has_logs=has_logs,
                has_emails=has_emails,
                has_slack=has_slack,
            )
        else:
            needed = _resolve_selected_tools(parsed, enabled_sources=enabled_sources)
            if "documents" in needed and not parsed.document_query:
                parsed = parsed.model_copy(update={"document_query": question})
            if "sql" in needed and not parsed.sql_question:
                parsed = parsed.model_copy(update={"sql_question": question})
            if any(t in _COMMS_LOG_TOOLS for t in needed) and not parsed.comms_logs_query:
                parsed = parsed.model_copy(update={"comms_logs_query": question})
            if enabled_sources is not None and parsed.route != "direct":
                parsed = parsed.model_copy(update={"selected_tools": needed})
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

    def search_comms_logs_node(state: OrchestratorState) -> dict:
        classification = state.get("classification")
        needed = _resolve_selected_tools(classification, enabled_sources=enabled_sources)
        base_q = (classification.comms_logs_query if classification else "") or state["question"]
        doc_res = state.get("document_result")
        sql_res = state.get("sql_result")
        prior_leads = _extract_orchestrator_leads(doc_res, sql_res)
        tools_executed = list(state.get("tools_executed", []))
        tool_status = dict(state.get("tool_status", {}))
        errors = list(state.get("errors", []))
        records: list[EvidenceRecord] = []

        # Run logs first so newly discovered bucket/file/entity leads enrich downstream emails & Slack search
        if "logs" in needed:
            log_q = f"{base_q} {prior_leads}".strip() if prior_leads else base_q
            try:
                res = logs_tool_fn(log_q, settings)
                if not res and log_q != base_q:
                    res = logs_tool_fn(base_q, settings)
                records.extend(res)
                tools_executed.append("search_logs")
                tool_status["search_logs"] = "ok" if res else "empty"
            except Exception as exc:
                tools_executed.append("search_logs")
                tool_status["search_logs"] = "error"
                errors.append(f"search_logs failed: {exc}")

        enriched_leads = _extract_orchestrator_leads(doc_res, sql_res, records)
        for key, tool_name, fn in (("emails", "search_emails", emails_tool_fn), ("slack", "search_slack", slack_tool_fn)):
            if key not in needed:
                continue
            comm_q = f"{enriched_leads} {base_q}".strip() if enriched_leads else base_q
            try:
                res = fn(comm_q, settings)
                if not res and comm_q != base_q:
                    res = fn(base_q, settings)
                records.extend(res)
                tools_executed.append(tool_name)
                tool_status[tool_name] = "ok" if res else "empty"
            except Exception as exc:
                tools_executed.append(tool_name)
                tool_status[tool_name] = "error"
                errors.append(f"{tool_name} failed: {exc}")

        # Pass-2 lead propagation: entity IDs/handles surfaced in Slack/emails (e.g., CR-*, PAY-*) feed back across comms/logs and empty SQL.
        post_leads = _extract_orchestrator_leads(doc_res, sql_res, records)
        seen_lead_set = set(enriched_leads.split())
        new_tokens = [tok for tok in post_leads.split() if tok not in seen_lead_set]
        updated_sql = sql_res
        if new_tokens:
            followup_q = " ".join(new_tokens[:8])
            existing_keys = {
                (r.source_type, r.source_identifier or r.source_reference)
                for r in records
            }
            for key, tool_name, fn in (
                ("logs", "search_logs", logs_tool_fn),
                ("emails", "search_emails", emails_tool_fn),
                ("slack", "search_slack", slack_tool_fn),
            ):
                if key not in needed:
                    continue
                try:
                    extra_res = fn(followup_q, settings)
                    added = False
                    for rec in extra_res:
                        dk = (rec.source_type, rec.source_identifier or rec.source_reference)
                        if dk not in existing_keys:
                            existing_keys.add(dk)
                            records.append(rec)
                            added = True
                    if added and tool_status.get(tool_name) == "empty":
                        tool_status[tool_name] = "ok"
                except Exception:
                    pass

            if "sql" in needed and (sql_res is None or sql_res.status in ("cannot_answer", "no_rows")):
                base_sql_q = (classification.sql_question if classification else "") or state["question"]
                try:
                    retry_sql = sql_tool_fn(
                        f"{base_sql_q} (Look up records matching discovered entities: {followup_q})",
                        settings,
                    )
                    if not isinstance(retry_sql, SqlQueryOutput):
                        retry_sql = SqlQueryOutput.model_validate(retry_sql)
                    if retry_sql.status == "ok" and retry_sql.row_count > 0:
                        updated_sql = retry_sql
                        tool_status["query_business_database"] = "ok"
                except Exception:
                    pass

        return {
            "sql_result": updated_sql,
            "comms_logs_records": records,
            "tools_executed": tools_executed,
            "tool_status": tool_status,
            "errors": errors,
        }

    def aggregate_evidence_node(state: OrchestratorState) -> dict:
        classification = state.get("classification")
        doc_res = state.get("document_result")
        sql_res = state.get("sql_result")
        comms_recs = list(state.get("comms_logs_records", []))
        tools_executed = list(state.get("tools_executed", []))
        tool_status = dict(state.get("tool_status", {}))
        errors = list(state.get("errors", []))

        raw_records = build_evidence_records(doc_res, sql_res) + comms_recs
        seen_keys: set[tuple[str, str]] = set()
        records: list[EvidenceRecord] = []
        for rec in raw_records:
            dedup_key = (rec.source_type, rec.source_identifier or rec.source_reference or rec.content[:120])
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            records.append(rec)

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
            try:
                text, used_model, err = invoke_with_fallback(
                    [
                        ("system", DIRECT_ANSWER_SYSTEM_PROMPT),
                        ("human", question),
                    ],
                    settings,
                    llm=synthesis_llm,
                    model_factory=model_factory,
                )
            except Exception as exc:
                text, used_model, err = None, None, str(exc)
            if text is None:
                errors.append(f"Direct response error: {err}")
                text = "Hello! I am your Multi-Source Business Intelligence Assistant. Ask a question about your indexed documents, SQLite/SQL tables, logs, emails, or Slack messages."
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

        try:
            text, used_model, err = invoke_with_fallback(
                messages,
                settings,
                llm=synthesis_llm,
                model_factory=model_factory,
            )
        except Exception as exc:
            text, used_model, err = None, None, str(exc)
        if text is None:
            errors.append(f"Final answer synthesis failed: {err}")
            text = _deterministic_fallback_report(question, records, analysis, errors)

        return {
            "final_response": text,
            "errors": errors,
            "model_used": used_model or state.get("model_used"),
        }

    def route_after_classification(state: OrchestratorState) -> str:
        needed = _resolve_selected_tools(state.get("classification"), enabled_sources=enabled_sources)
        if not needed:
            return "generate_final_answer"
        if "documents" in needed:
            return "search_documents"
        if "sql" in needed:
            return "query_database"
        return "search_comms_logs"

    def route_after_documents(state: OrchestratorState) -> str:
        needed = _resolve_selected_tools(state.get("classification"), enabled_sources=enabled_sources)
        if "sql" in needed:
            return "query_database"
        if any(t in _COMMS_LOG_TOOLS for t in needed):
            return "search_comms_logs"
        return "aggregate_evidence"

    def route_after_sql(state: OrchestratorState) -> str:
        needed = _resolve_selected_tools(state.get("classification"), enabled_sources=enabled_sources)
        if any(t in _COMMS_LOG_TOOLS for t in needed):
            return "search_comms_logs"
        return "aggregate_evidence"

    graph = StateGraph(OrchestratorState)
    graph.add_node("classify_query", classify_query_node)
    graph.add_node("search_documents", search_documents_node)
    graph.add_node("query_database", query_database_node)
    graph.add_node("search_comms_logs", search_comms_logs_node)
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
            "search_comms_logs": "search_comms_logs",
        },
    )
    graph.add_conditional_edges(
        "search_documents",
        route_after_documents,
        {
            "query_database": "query_database",
            "search_comms_logs": "search_comms_logs",
            "aggregate_evidence": "aggregate_evidence",
        },
    )
    graph.add_conditional_edges(
        "query_database",
        route_after_sql,
        {
            "search_comms_logs": "search_comms_logs",
            "aggregate_evidence": "aggregate_evidence",
        },
    )
    graph.add_edge("search_comms_logs", "aggregate_evidence")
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
        "comms_logs_records": [],
        "evidence_records": [],
        "analysis": None,
        "tools_executed": [],
        "tool_status": {},
        "final_response": "",
        "errors": [],
        "model_used": None,
    }
    return app.invoke(initial_state)
