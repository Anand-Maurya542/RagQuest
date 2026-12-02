from __future__ import annotations

import argparse
import sys
from dataclasses import replace

from sqlalchemy import create_engine, text

from src.config import PROJECT_ROOT, get_settings
from src.embeddings import GeminiRetrievalEmbeddings, verify_embedding_dimension
from src.ingestion import SUPPORTED_EXTENSIONS, index_file_bytes
from src.investigation_graph import run_business_investigation
from src.orchestrator import run_orchestrator
from src.rag import answer_question
from src.retrieval import retrieve_evidence
from src.sql_qa import answer_sql_question
from src.sql_schema import list_business_tables
from src.structured_ingestion import load_structured_file_bytes
from src.vector_store import (
    build_vector_store,
    check_database_health,
    get_indexed_document_id,
    get_vector_store,
)


def cmd_health() -> int:
    settings = get_settings()
    print(f"Config OK | chat={settings.chat_model} | embed={settings.embedding_model} ({settings.embedding_dimensions}d)")
    health = check_database_health(settings)
    print(
        f"Database OK | url={health['database_url']} | pgvector={health['pgvector_enabled']} | "
        f"table={health['table_name']} (exists={health['table_exists']}, dim={health['vector_dimension']}) | "
        f"docs={health['document_count']} | chunks={health['chunk_count']}"
    )
    biz_tables = list_business_tables(settings)
    print(f"SQL Schema OK | schema={settings.sql_schema_name} | tables={biz_tables}")
    return 0


def cmd_index_docs() -> int:
    settings = get_settings()
    store = get_vector_store()
    files = sorted(
        p for p in settings.documents_dir.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    for path in files:
        existing_id = get_indexed_document_id(path.name, settings)
        res = index_file_bytes(
            path.name,
            path.read_bytes(),
            store,
            settings,
            existing_doc_id=existing_id,
        )
        print(f"{res.source}: {res.status} ({res.chunk_count} chunks)")
    return 0


def cmd_smoke() -> int:
    settings = get_settings()
    smoke_table = f"{settings.vector_table_name}_smoke_tmp"
    smoke_settings = replace(settings, vector_table_name=smoke_table)

    embeddings = GeminiRetrievalEmbeddings(
        api_key=settings.gemini_api_key,
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
    )
    actual_dim = verify_embedding_dimension(embeddings, settings.embedding_dimensions)
    print(f"Embedding smoke OK | dim={actual_dim}")

    sample_path = PROJECT_ROOT / "data" / "sample" / "sample_q3_business_update.md"
    sample_bytes = sample_path.read_bytes()

    sql_engine = create_engine(settings.database_url)
    try:
        store = build_vector_store(smoke_settings, verify_embeddings=False)
        res1 = index_file_bytes(sample_path.name, sample_bytes, store, smoke_settings)
        existing_id = get_indexed_document_id(sample_path.name, smoke_settings)
        res2 = index_file_bytes(
            sample_path.name,
            sample_bytes,
            store,
            smoke_settings,
            existing_doc_id=existing_id,
        )
        print(f"Indexing smoke OK | first={res1.status} ({res1.chunk_count} chunks) | second={res2.status}")

        evidence = retrieve_evidence(
            "What was the Q3 enterprise renewal rate and which region led growth?",
            store,
            smoke_settings,
        )
        print(
            f"Retrieval smoke OK | hits={len(evidence)} | top_source={evidence[0].source} | "
            f"distance={evidence[0].score:.4f}"
        )

        rag_res = answer_question(
            "What was the Q3 enterprise renewal rate and which region led growth?",
            store,
            smoke_settings,
            index_chunk_count=res1.chunk_count,
        )
        print(
            f"RAG chat smoke OK | model={rag_res.model_used} | "
            f"citations={len(rag_res.evidence)} | answer={rag_res.answer}"
        )
    finally:
        with sql_engine.begin() as conn:
            conn.execute(text(f'DROP TABLE IF EXISTS "public"."{smoke_table}"'))
        sql_engine.dispose()
    return 0


def cmd_smoke_sql() -> int:
    settings = get_settings()
    smoke_schema = f"{settings.sql_schema_name}_smoke_tmp"
    smoke_settings = replace(settings, sql_schema_name=smoke_schema)

    sample_csv = PROJECT_ROOT / "data" / "sample" / "sample_creator_payouts.csv"
    csv_bytes = sample_csv.read_bytes()

    sql_engine = create_engine(settings.database_url)
    try:
        res1 = load_structured_file_bytes(sample_csv.name, csv_bytes, smoke_settings, engine=sql_engine)
        res2 = load_structured_file_bytes(sample_csv.name, csv_bytes, smoke_settings, engine=sql_engine)
        print(
            f"Structured load smoke OK | first={res1[0].status} ({res1[0].row_count} rows) | "
            f"second={res2[0].status}"
        )

        sql_res = answer_sql_question(
            "Which creator received a Q3 payout despite failing onboarding, how much was paid, and who approved it?",
            smoke_settings,
        )
        print(f"SQL QA smoke OK | model={sql_res.model_used} | rows={sql_res.row_count}")
        print(f"SQL: {sql_res.sql}")
        print(f"Answer: {sql_res.answer}")
        if sql_res.error:
            return 1
    finally:
        with sql_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{smoke_schema}" CASCADE'))
        sql_engine.dispose()
    return 0


def cmd_smoke_m3() -> int:
    settings = get_settings()
    store = get_vector_store()
    state = run_orchestrator(
        "Which creator received a major Q3 payout despite failing mandatory onboarding/KYC requirements? "
        "How much was paid, who approved it, and what onboarding/monetization policy applies?",
        settings,
        vector_store=store,
    )
    classification = state["classification"]
    print(
        f"M3 StateGraph OK | route={classification.route if classification else None} | "
        f"model={state['model_used']} | tools={state['tools_executed']} | status={state['tool_status']}"
    )
    print("Errors:", state["errors"])
    print("Citations:", [f"{r.evidence_id}:{r.source_reference}" for r in state["evidence_records"]])
    print("Final response:\n", state["final_response"])
    return 0


def cmd_smoke_m5() -> int:
    settings = get_settings()
    store = get_vector_store()
    state = run_business_investigation(
        "Investigate MWI creator monetization compliance and payout risk across Q3 2026: "
        "check whether unverified/non-compliant creators received payouts, quantify payout amounts, "
        "and evaluate alignment with MWI_Creator_Monetization_Policy_v4.pdf.",
        settings,
        vector_store=store,
        max_iterations=2,
    )
    print(
        f"M5 Investigation OK | category={state['understanding'].problem_category if state['understanding'] else None} | "
        f"iterations={state['iteration']} | findings={len(state['verified_findings'])} | "
        f"evidence={len(state['evidence_records'])} | errors={len(state['errors'])}"
    )
    print("Report:\n", state["final_report"])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Business Intelligence Assistant CLI checks")
    parser.add_argument(
        "command",
        choices=["health", "index-docs", "smoke", "smoke-sql", "smoke-m3", "smoke-m5"],
        help="Command to execute",
    )
    args = parser.parse_args()

    try:
        if args.command == "health":
            return cmd_health()
        if args.command == "index-docs":
            return cmd_index_docs()
        if args.command == "smoke":
            return cmd_smoke()
        if args.command == "smoke-sql":
            return cmd_smoke_sql()
        if args.command == "smoke-m3":
            return cmd_smoke_m3()
        return cmd_smoke_m5()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
