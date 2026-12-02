from __future__ import annotations

import json
import re
import statistics
import time
from pathlib import Path

from src.config import PROJECT_ROOT, Settings, get_settings
from src.orchestrator import run_orchestrator
from src.orchestrator_schemas import EvidenceRecord, OrchestratorState
from src.vector_store import get_vector_store

_CITE_ID_RE = re.compile(r"\[((?:DOC|SQL)-\d+)\]")
_ABSTENTION_MARKERS = (
    "insufficient",
    "not found",
    "not contain",
    "no matching",
    "no records",
    "cannot ",
    "could not ",
    "unavailable",
    "does not exist",
    "do not exist",
    "missing",
    "0 rows",
    "zero rows",
    "no evidence",
    "not mentioned",
    "not specified",
    "unable to",
)


def load_eval_dataset(path: Path | None = None) -> list[dict]:
    target = path or (PROJECT_ROOT / "evals" / "milestone4_eval_dataset.json")
    return json.loads(target.read_text(encoding="utf-8"))


def _norm(text: str) -> str:
    # Normalize commas inside numbers (e.g. 600,000 -> 600000) for robust numeric fact matching.
    return re.sub(r"(?<=\d),(?=\d)", "", text).lower()


def check_citation_validity(final_response: str, evidence_records: list[EvidenceRecord]) -> dict:
    """Verify inline [DOC-k]/[SQL-k] citations in the answer match actual retrieved evidence IDs."""
    valid_ids = {rec.evidence_id for rec in evidence_records}
    cited_ids = _CITE_ID_RE.findall(final_response)
    fabricated = [cid for cid in cited_ids if cid not in valid_ids]
    missing_refs = [
        rec.evidence_id
        for rec in evidence_records
        if not rec.source_name or not rec.source_reference or not rec.content.strip()
    ]
    return {
        "cited_ids": sorted(set(cited_ids)),
        "valid_ids": sorted(valid_ids),
        "fabricated_citations": fabricated,
        "incomplete_records": missing_refs,
        "citation_valid": (len(fabricated) == 0 and len(missing_refs) == 0),
    }


def score_eval_case(case: dict, state: OrchestratorState, latency_ms: float) -> dict:
    """Score one completed OrchestratorState against ground-truth expectations."""
    classification = state.get("classification")
    actual_route = classification.route if classification else None
    actual_tools = list(state.get("tools_executed", []))
    tool_status = dict(state.get("tool_status", {}))
    doc_res = state.get("document_result")
    sql_res = state.get("sql_result")
    records = list(state.get("evidence_records", []))
    answer = state.get("final_response", "")

    route_match = actual_route == case["expected_route"]
    tools_match = actual_tools == case["expected_tools"]

    # Document retrieval quality
    exp_sources = case.get("expected_doc_sources") or []
    exp_pages = case.get("expected_doc_pages") or []
    retrieved_sources = {c.source for c in doc_res.chunks} if doc_res else set()
    retrieved_pages = {
        c.page for c in doc_res.chunks
        if c.page is not None and (not exp_sources or c.source in exp_sources)
    } if doc_res else set()

    doc_source_recall = (
        sum(1 for s in exp_sources if s in retrieved_sources) / len(exp_sources)
        if exp_sources
        else None
    )
    doc_page_hit = (
        any(p in retrieved_pages for p in exp_pages)
        if exp_pages
        else None
    )

    # SQL traceability
    exp_tables = case.get("expected_sql_tables") or []
    actual_tables_short = {
        t.split(".")[-1].lower() for t in (sql_res.table_names if sql_res else [])
    }
    sql_table_recall = (
        sum(1 for t in exp_tables if t.lower() in actual_tables_short) / len(exp_tables)
        if exp_tables
        else None
    )

    # Faithfulness / factual recall / abstention
    norm_answer = _norm(answer)
    exp_facts = case.get("expected_facts") or []
    matched_facts = [f for f in exp_facts if _norm(f) in norm_answer]
    fact_recall = (len(matched_facts) / len(exp_facts)) if exp_facts else None

    abstention_ok = None
    if case.get("expect_abstention"):
        abstention_ok = any(marker in norm_answer for marker in _ABSTENTION_MARKERS)

    cite_check = check_citation_validity(answer, records)

    return {
        "id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "expected_route": case["expected_route"],
        "actual_route": actual_route,
        "route_match": route_match,
        "expected_tools": case["expected_tools"],
        "actual_tools": actual_tools,
        "tools_match": tools_match,
        "tool_status": tool_status,
        "doc_source_recall": doc_source_recall,
        "doc_page_hit": doc_page_hit,
        "retrieved_doc_refs": [
            f"{c.source}#p{c.page}" if c.page is not None else c.source
            for c in (doc_res.chunks if doc_res else [])
        ],
        "sql_table_recall": sql_table_recall,
        "sql_executed": sql_res.sql if sql_res else None,
        "sql_row_count": sql_res.row_count if sql_res else None,
        "fact_recall": fact_recall,
        "missing_facts": [f for f in exp_facts if f not in matched_facts],
        "abstention_ok": abstention_ok,
        "citation_valid": cite_check["citation_valid"],
        "fabricated_citations": cite_check["fabricated_citations"],
        "errors": list(state.get("errors", [])),
        "model_used": state.get("model_used"),
        "latency_ms": round(latency_ms, 1),
        "answer_preview": answer[:400],
    }


def summarize_eval_results(results: list[dict]) -> dict:
    """Aggregate retrieval, citation, routing, faithfulness, and latency metrics."""
    latencies = [r["latency_ms"] for r in results]
    doc_recalls = [r["doc_source_recall"] for r in results if r["doc_source_recall"] is not None]
    page_hits = [1.0 if r["doc_page_hit"] else 0.0 for r in results if r["doc_page_hit"] is not None]
    sql_recalls = [r["sql_table_recall"] for r in results if r["sql_table_recall"] is not None]
    fact_recalls = [r["fact_recall"] for r in results if r["fact_recall"] is not None]
    abstentions = [1.0 if r["abstention_ok"] else 0.0 for r in results if r["abstention_ok"] is not None]

    sorted_lat = sorted(latencies)
    p95_idx = min(len(sorted_lat) - 1, int(0.95 * len(sorted_lat))) if sorted_lat else 0

    return {
        "total_cases": len(results),
        "route_accuracy": round(sum(1 for r in results if r["route_match"]) / len(results), 4) if results else 0.0,
        "tool_selection_accuracy": round(sum(1 for r in results if r["tools_match"]) / len(results), 4) if results else 0.0,
        "citation_accuracy": round(sum(1 for r in results if r["citation_valid"]) / len(results), 4) if results else 0.0,
        "doc_source_recall": round(statistics.mean(doc_recalls), 4) if doc_recalls else None,
        "doc_page_hit_rate": round(statistics.mean(page_hits), 4) if page_hits else None,
        "sql_table_recall": round(statistics.mean(sql_recalls), 4) if sql_recalls else None,
        "mean_fact_recall": round(statistics.mean(fact_recalls), 4) if fact_recalls else None,
        "abstention_rate": round(statistics.mean(abstentions), 4) if abstentions else None,
        "latency_ms": {
            "min": round(min(latencies), 1) if latencies else 0.0,
            "p50": round(statistics.median(latencies), 1) if latencies else 0.0,
            "mean": round(statistics.mean(latencies), 1) if latencies else 0.0,
            "p95": round(sorted_lat[p95_idx], 1) if sorted_lat else 0.0,
            "max": round(max(latencies), 1) if latencies else 0.0,
        },
        "error_cases": [r["id"] for r in results if r["errors"]],
    }


def run_live_evaluation(
    dataset_path: Path | None = None,
    output_path: Path | None = None,
    settings: Settings | None = None,
) -> dict:
    """Execute the full evaluation dataset against live PostgreSQL, pgvector, and Gemini."""
    cfg = settings or get_settings()
    store = get_vector_store()
    cases = load_eval_dataset(dataset_path)
    results: list[dict] = []

    for case in cases:
        t0 = time.perf_counter()
        state = run_orchestrator(case["question"], cfg, vector_store=store)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        scored = score_eval_case(case, state, elapsed_ms)
        results.append(scored)
        print(
            f"[{scored['id']}] route={scored['actual_route']} (exp={scored['expected_route']}) | "
            f"tools_ok={scored['tools_match']} | cite_ok={scored['citation_valid']} | "
            f"facts={scored['fact_recall']} | abst={scored['abstention_ok']} | {scored['latency_ms']}ms",
            flush=True,
        )

    report = {"summary": summarize_eval_results(results), "cases": results}
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    out_file = PROJECT_ROOT / "evals" / "latest_eval_results.json"
    summary_report = run_live_evaluation(output_path=out_file)
    print("\nSUMMARY:", json.dumps(summary_report["summary"], indent=2))
