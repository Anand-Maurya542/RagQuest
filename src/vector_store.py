from __future__ import annotations

import re
from functools import lru_cache

from langchain_postgres import Column, PGEngine, PGVectorStore
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from src.config import Settings, get_settings
from src.embeddings import GeminiRetrievalEmbeddings, verify_embedding_dimension

METADATA_COLUMN_SPECS = [
    Column(name="source", data_type="TEXT", nullable=False),
    Column(name="document_id", data_type="TEXT", nullable=False),
    Column(name="file_type", data_type="TEXT", nullable=False),
    Column(name="page", data_type="INTEGER", nullable=True),
    Column(name="chunk_index", data_type="INTEGER", nullable=False),
    Column(name="start_index", data_type="INTEGER", nullable=True),
]
METADATA_COLUMN_NAMES = [col.name for col in METADATA_COLUMN_SPECS]
_VECTOR_DIM_RE = re.compile(r"^vector\((\d+)\)$")


def _parse_vector_dimension(pg_type: str | None) -> int | None:
    if not pg_type:
        return None
    match = _VECTOR_DIM_RE.match(pg_type.strip())
    return int(match.group(1)) if match else None


def _connect_sql_engine(settings: Settings):
    return create_engine(settings.database_url, pool_pre_ping=True)


def ensure_pgvector_extension(settings: Settings) -> None:
    """Verify PostgreSQL connectivity and enable the pgvector extension safely."""
    sql_engine = _connect_sql_engine(settings)
    try:
        with sql_engine.begin() as conn:
            conn.execute(text("SELECT 1"))
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            ext = conn.execute(
                text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one_or_none()
            if ext != "vector":
                raise RuntimeError("The 'vector' extension could not be enabled in PostgreSQL.")
    except SQLAlchemyError as exc:
        raise RuntimeError(
            f"Could not connect to PostgreSQL at {settings.safe_database_url()}. "
            "Verify Docker PostgreSQL is running (`docker compose up -d db`) and DATABASE_URL is valid."
        ) from exc
    finally:
        sql_engine.dispose()


def inspect_vector_table(settings: Settings) -> dict:
    """Inspect whether the vector table exists, its vector dimension, and metadata columns."""
    sql_engine = _connect_sql_engine(settings)
    try:
        with sql_engine.connect() as conn:
            exists = bool(
                conn.execute(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM information_schema.tables
                            WHERE table_schema = 'public' AND table_name = :table_name
                        )
                        """
                    ),
                    {"table_name": settings.vector_table_name},
                ).scalar_one()
            )
            if not exists:
                return {"exists": False, "vector_dimension": None, "columns": set()}

            pg_type = conn.execute(
                text(
                    """
                    SELECT format_type(a.atttypid, a.atttypmod)
                    FROM pg_attribute a
                    JOIN pg_class c ON a.attrelid = c.oid
                    JOIN pg_namespace n ON c.relnamespace = n.oid
                    WHERE n.nspname = 'public'
                      AND c.relname = :table_name
                      AND a.attname = 'embedding'
                      AND NOT a.attisdropped
                    """
                ),
                {"table_name": settings.vector_table_name},
            ).scalar_one_or_none()

            cols = set(
                conn.execute(
                    text(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = :table_name
                        """
                    ),
                    {"table_name": settings.vector_table_name},
                ).scalars()
            )
            return {
                "exists": True,
                "vector_dimension": _parse_vector_dimension(pg_type),
                "columns": cols,
            }
    finally:
        sql_engine.dispose()


def get_indexed_document_id(source: str, settings: Settings) -> str | None:
    """Return the stored SHA-256 document_id for a source filename, or None if not indexed."""
    info = inspect_vector_table(settings)
    if not info["exists"] or "document_id" not in info["columns"]:
        return None

    sql_engine = _connect_sql_engine(settings)
    try:
        with sql_engine.connect() as conn:
            return conn.execute(
                text(
                    f'SELECT document_id FROM "public"."{settings.vector_table_name}" '
                    "WHERE source = :source LIMIT 1"
                ),
                {"source": source},
            ).scalar_one_or_none()
    finally:
        sql_engine.dispose()


def get_index_stats(settings: Settings) -> dict:
    """Return total chunk count and per-source breakdown without altering table state."""
    info = inspect_vector_table(settings)
    if not info["exists"]:
        return {"table_exists": False, "chunk_count": 0, "document_count": 0, "sources": []}

    sql_engine = _connect_sql_engine(settings)
    try:
        with sql_engine.connect() as conn:
            total = int(
                conn.execute(
                    text(f'SELECT COUNT(*) FROM "public"."{settings.vector_table_name}"')
                ).scalar_one()
            )
            rows = conn.execute(
                text(
                    f"""
                    SELECT source, file_type, COUNT(*) AS chunk_count
                    FROM "public"."{settings.vector_table_name}"
                    GROUP BY source, file_type
                    ORDER BY source
                    """
                )
            ).mappings()
            sources = [dict(row) for row in rows]
            return {
                "table_exists": True,
                "chunk_count": total,
                "document_count": len(sources),
                "sources": sources,
            }
    finally:
        sql_engine.dispose()


def check_database_health(settings: Settings) -> dict:
    """Run a non-destructive PostgreSQL + pgvector health check."""
    ensure_pgvector_extension(settings)
    table_info = inspect_vector_table(settings)
    stats = get_index_stats(settings)
    return {
        "ok": True,
        "database_url": settings.safe_database_url(),
        "pgvector_enabled": True,
        "table_name": settings.vector_table_name,
        "table_exists": table_info["exists"],
        "vector_dimension": table_info["vector_dimension"],
        "chunk_count": stats["chunk_count"],
        "document_count": stats["document_count"],
        "sources": stats["sources"],
    }


def build_vector_store(
    settings: Settings,
    verify_embeddings: bool = True,
) -> PGVectorStore:
    """Ensure pgvector, validate embedding dimensions, init table if needed, and open PGVectorStore."""
    ensure_pgvector_extension(settings)

    embeddings = GeminiRetrievalEmbeddings(
        api_key=settings.gemini_api_key,
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
    )
    if verify_embeddings:
        verify_embedding_dimension(embeddings, settings.embedding_dimensions)

    table_info = inspect_vector_table(settings)
    engine = PGEngine.from_connection_string(url=settings.database_url)

    if table_info["exists"]:
        existing_dim = table_info["vector_dimension"]
        if existing_dim is not None and existing_dim != settings.embedding_dimensions:
            raise RuntimeError(
                f"Vector dimension mismatch for table '{settings.vector_table_name}': "
                f"table has vector({existing_dim}), configured EMBEDDING_DIMENSIONS={settings.embedding_dimensions}. "
                "Do not mix incompatible embeddings. Update EMBEDDING_DIMENSIONS, choose a new VECTOR_TABLE_NAME, "
                "or drop/recreate the table before re-indexing."
            )
        missing_cols = [c for c in METADATA_COLUMN_NAMES if c not in table_info["columns"]]
        if missing_cols:
            raise RuntimeError(
                f"Existing table '{settings.vector_table_name}' is missing metadata columns {missing_cols}. "
                "Drop and recreate the table or set a new VECTOR_TABLE_NAME in .env."
            )
    else:
        engine.init_vectorstore_table(
            table_name=settings.vector_table_name,
            vector_size=settings.embedding_dimensions,
            metadata_columns=METADATA_COLUMN_SPECS,
        )

    return PGVectorStore.create_sync(
        engine=engine,
        table_name=settings.vector_table_name,
        embedding_service=embeddings,
        metadata_columns=METADATA_COLUMN_NAMES,
    )


@lru_cache(maxsize=1)
def get_vector_store() -> PGVectorStore:
    """Return a cached PGVectorStore using settings from the environment."""
    return build_vector_store(get_settings())
