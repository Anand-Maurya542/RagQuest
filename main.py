from __future__ import annotations

import argparse
import sys
from dataclasses import replace

from sqlalchemy import create_engine, text

from src.config import PROJECT_ROOT, get_settings
from src.embeddings import GeminiRetrievalEmbeddings, verify_embedding_dimension
from src.ingestion import index_file_bytes
from src.rag import answer_question
from src.retrieval import retrieve_evidence
from src.vector_store import (
    build_vector_store,
    check_database_health,
    get_indexed_document_id,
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Business Intelligence Assistant CLI checks")
    parser.add_argument("command", choices=["health", "smoke"], help="Check to execute")
    args = parser.parse_args()

    try:
        if args.command == "health":
            return cmd_health()
        return cmd_smoke()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
