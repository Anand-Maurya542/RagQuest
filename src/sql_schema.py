from __future__ import annotations

from sqlalchemy import create_engine, text

from src.config import Settings
from src.models import TableSchemaInfo
from src.structured_ingestion import MANIFEST_TABLE


def list_business_tables(settings: Settings, engine=None) -> list[str]:
    """List user-loaded business tables in the dedicated SQL schema."""
    own_engine = engine is None
    sql_engine = engine or create_engine(settings.database_url, pool_pre_ping=True)
    try:
        with sql_engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = :schema
                      AND table_type = 'BASE TABLE'
                      AND table_name != :manifest
                    ORDER BY table_name
                    """
                ),
                {"schema": settings.sql_schema_name, "manifest": MANIFEST_TABLE},
            ).scalars()
            return list(rows)
    finally:
        if own_engine:
            sql_engine.dispose()


def inspect_business_schema(
    settings: Settings,
    sample_limit: int = 3,
    engine=None,
) -> list[TableSchemaInfo]:
    """Inspect columns, PostgreSQL types, row counts, and sample rows for business tables."""
    own_engine = engine is None
    sql_engine = engine or create_engine(settings.database_url, pool_pre_ping=True)
    schema = settings.sql_schema_name
    infos: list[TableSchemaInfo] = []

    try:
        table_names = list_business_tables(settings, engine=sql_engine)
        if not table_names:
            return []

        with sql_engine.connect() as conn:
            for table_name in table_names:
                col_rows = conn.execute(
                    text(
                        """
                        SELECT column_name, data_type
                        FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = :table_name
                        ORDER BY ordinal_position
                        """
                    ),
                    {"schema": schema, "table_name": table_name},
                ).all()
                columns = [(str(r[0]), str(r[1])) for r in col_rows]

                row_count = int(
                    conn.execute(
                        text(f'SELECT COUNT(*) FROM "{schema}"."{table_name}"')
                    ).scalar_one()
                )
                sample_mappings = conn.execute(
                    text(f'SELECT * FROM "{schema}"."{table_name}" LIMIT :lim'),
                    {"lim": sample_limit},
                ).mappings()
                sample_rows = [dict(row) for row in sample_mappings]

                infos.append(
                    TableSchemaInfo(
                        table_name=table_name,
                        row_count=row_count,
                        columns=columns,
                        sample_rows=sample_rows,
                    )
                )
        return infos
    finally:
        if own_engine:
            sql_engine.dispose()


def _truncate_cell(value, max_len: int = 80) -> str:
    text_val = repr(value) if value is not None else "NULL"
    return text_val if len(text_val) <= max_len else text_val[: max_len - 3] + "..."


def format_schema_for_prompt(tables: list[TableSchemaInfo], schema_name: str) -> str:
    """Format inspected tables and sample rows clearly for NL-to-SQL prompting."""
    if not tables:
        return "No structured business tables are currently loaded."

    sections: list[str] = []
    for table in tables:
        col_lines = [f"  - {name}: {dtype}" for name, dtype in table.columns]
        sample_lines = []
        for idx, row in enumerate(table.sample_rows, start=1):
            rendered = ", ".join(f"{k}={_truncate_cell(v)}" for k, v in row.items())
            sample_lines.append(f"  Sample {idx}: {rendered}")

        block = [
            f"Table: {schema_name}.{table.table_name} ({table.row_count} rows)",
            "Columns:",
            *col_lines,
        ]
        if sample_lines:
            block.append("Sample rows:")
            block.extend(sample_lines)
        sections.append("\n".join(block))

    return "\n\n".join(sections)
