from __future__ import annotations

import re
import time

import sqlparse
from sqlalchemy import create_engine, text
from sqlparse import tokens as T

from src.config import Settings
from src.models import SqlExecutionResult
from src.sql_schema import list_business_tables

_FORBIDDEN_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "TRUNCATE",
    "CREATE",
    "REPLACE",
    "MERGE",
    "UPSERT",
    "GRANT",
    "REVOKE",
    "COPY",
    "CALL",
    "DO",
    "EXECUTE",
    "PREPARE",
    "DEALLOCATE",
    "VACUUM",
    "ANALYZE",
    "CLUSTER",
    "LOCK",
    "SET",
    "RESET",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT",
    "SHOW",
    "EXPLAIN",
    "INTO",  # blocks SELECT ... INTO new_table
}

_FORBIDDEN_IDENTIFIERS = {
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "pg_sleep",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "lo_import",
    "lo_export",
    "dblink",
    "dblink_exec",
    "pg_catalog",
    "pg_shadow",
    "pg_roles",
    "pg_authid",
    "information_schema",
}

_CTE_NAME_RE = re.compile(
    r"(?:\bWITH(?:\s+RECURSIVE)?|\)\s*,)\s*([a-zA-Z_][a-zA-Z0-9_]*)\s+AS\s*\(",
    re.IGNORECASE,
)
_TABLE_REF_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+([a-zA-Z_\"][a-zA-Z0-9_\"$.]*)",
    re.IGNORECASE,
)


def _strip_code_fences(raw_sql: str) -> str:
    cleaned = raw_sql.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _extract_cte_names(sql: str) -> set[str]:
    return {match.group(1).lower() for match in _CTE_NAME_RE.finditer(sql)}


def _extract_table_references(sql: str) -> list[tuple[str | None, str]]:
    refs: list[tuple[str | None, str]] = []
    for match in _TABLE_REF_RE.finditer(sql):
        raw_ident = match.group(1).strip()
        if raw_ident.startswith("("):
            continue
        parts = [p.strip('"').lower() for p in raw_ident.split(".") if p.strip('"')]
        if len(parts) == 1:
            refs.append((None, parts[0]))
        elif len(parts) == 2:
            refs.append((parts[0], parts[1]))
        else:
            refs.append((".".join(parts[:-1]), parts[-1]))
    return refs


def validate_read_only_sql(
    raw_sql: str,
    allowed_tables: set[str],
    schema_name: str = "biz",
) -> str:
    """Strictly validate that SQL is a single read-only SELECT targeting allowlisted business tables."""
    if not allowed_tables:
        raise ValueError("No business tables are loaded to query.")

    cleaned = _strip_code_fences(raw_sql)
    if not cleaned:
        raise ValueError("Generated SQL query is empty.")

    # Reject comments upfront or strip and verify nothing dangerous remains.
    stripped = sqlparse.format(cleaned, strip_comments=True).strip()
    if not stripped:
        raise ValueError("SQL query contains only comments.")

    statements = [s for s in sqlparse.parse(stripped) if s.value.strip() and s.value.strip() != ";"]
    if len(statements) != 1:
        raise ValueError("Only a single SQL SELECT statement is allowed.")

    stmt = statements[0]
    normalized_sql = stmt.value.strip().rstrip(";").strip()
    if ";" in normalized_sql:
        raise ValueError("Multiple SQL statements or embedded semicolons are not allowed.")

    if stmt.get_type() != "SELECT":
        raise ValueError(f"Only SELECT queries are permitted (got {stmt.get_type()}).")

    # Inspect every non-string token for forbidden keywords or system functions.
    for token in stmt.flatten():
        if token.is_whitespace or token.ttype in T.Literal.String:
            continue
        upper_val = token.value.upper()
        lower_val = token.value.lower().strip('"')
        if token.ttype in (T.Keyword, T.Keyword.DDL, T.Keyword.DML) and upper_val in _FORBIDDEN_KEYWORDS:
            raise ValueError(f"Forbidden SQL keyword '{upper_val}' in read-only query.")
        if upper_val in {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE", "GRANT", "REVOKE", "COPY", "CALL", "EXECUTE"}:
            raise ValueError(f"Forbidden SQL keyword '{upper_val}' in read-only query.")
        if lower_val in _FORBIDDEN_IDENTIFIERS:
            raise ValueError(f"Access to system identifier '{lower_val}' is forbidden.")

    cte_names = _extract_cte_names(normalized_sql)
    allowed_lower = {name.lower() for name in allowed_tables}
    schema_lower = schema_name.lower()

    refs = _extract_table_references(normalized_sql)
    if not refs:
        raise ValueError("Query must reference at least one allowlisted business table.")

    for ref_schema, ref_table in refs:
        if ref_schema is None and ref_table in cte_names:
            continue
        if ref_schema is not None and ref_schema != schema_lower:
            raise ValueError(
                f"Schema '{ref_schema}' is not allowlisted; only '{schema_lower}' business tables may be queried."
            )
        if ref_table not in allowed_lower:
            raise ValueError(
                f"Table '{ref_table}' is not in the allowlisted business tables: {sorted(allowed_lower)}."
            )

    return normalized_sql


def execute_read_only_sql(
    raw_sql: str,
    settings: Settings,
    allowed_tables: set[str] | None = None,
    engine=None,
) -> SqlExecutionResult:
    """Validate and run a bounded read-only SQL query against the business schema."""
    own_engine = engine is None
    db_url = settings.readonly_database_url or settings.database_url
    sql_engine = engine or create_engine(db_url, pool_pre_ping=True)

    try:
        if allowed_tables is None:
            allowed_tables = set(list_business_tables(settings, engine=sql_engine))

        validated_sql = validate_read_only_sql(
            raw_sql,
            allowed_tables=allowed_tables,
            schema_name=settings.sql_schema_name,
        )

        wrapped_sql = (
            f"SELECT * FROM ({validated_sql}) AS _readonly_query "
            "LIMIT :limit_plus_one"
        )
        started = time.perf_counter()
        with sql_engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                conn.execute(text(f"SET LOCAL statement_timeout = '{int(settings.sql_timeout_ms)}'"))
                conn.execute(text(f'SET LOCAL search_path TO "{settings.sql_schema_name}"'))

                result = conn.execute(
                    text(wrapped_sql),
                    {"limit_plus_one": settings.max_sql_rows + 1},
                )
                columns = list(result.keys())
                fetched = [dict(row) for row in result.mappings().all()]

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        truncated = len(fetched) > settings.max_sql_rows
        rows = fetched[: settings.max_sql_rows]

        return SqlExecutionResult(
            sql=validated_sql,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            execution_ms=round(elapsed_ms, 2),
        )
    finally:
        if own_engine:
            sql_engine.dispose()
