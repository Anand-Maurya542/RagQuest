from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from src.config import Settings
from src.models import SqlExecutionResult, TableSchemaInfo
from src.sql_executor import _extract_table_references, validate_read_only_sql


def get_sqlite_path(settings: Settings) -> Path:
    return settings.data_dir / "database" / "mwi_enterprise.db"


def list_sqlite_tables(db_path: Path) -> list[str]:
    if not db_path.exists():
        return []
    uri = f"file:{db_path.resolve()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.execute("PRAGMA query_only = ON")
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [str(r[0]) for r in rows]


def get_sqlite_primary_keys(db_path: Path) -> dict[str, list[str]]:
    if not db_path.exists():
        return {}
    uri = f"file:{db_path.resolve()}?mode=ro"
    pk_map: dict[str, list[str]] = {}
    with sqlite3.connect(uri, uri=True) as conn:
        conn.execute("PRAGMA query_only = ON")
        for table in list_sqlite_tables(db_path):
            info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            pks = [str(r[1]) for r in sorted(info, key=lambda x: x[5]) if r[5] > 0]
            pk_map[table] = pks
    return pk_map


def inspect_sqlite_schema(db_path: Path, sample_limit: int = 3) -> list[TableSchemaInfo]:
    if not db_path.exists():
        return []
    uri = f"file:{db_path.resolve()}?mode=ro"
    infos: list[TableSchemaInfo] = []
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        for table in list_sqlite_tables(db_path):
            cols = [
                (str(r[1]), str(r[2] or "TEXT"))
                for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            ]
            cnt = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            samples = [
                dict(r)
                for r in conn.execute(f'SELECT * FROM "{table}" LIMIT ?', (sample_limit,)).fetchall()
            ]
            infos.append(
                TableSchemaInfo(
                    table_name=table,
                    row_count=cnt,
                    columns=cols,
                    sample_rows=samples,
                )
            )
    return infos


def _strip_schema_prefix_for_sqlite(sql: str, schema_name: str) -> str:
    # Allow LLM queries written as `creators`, `sqlite.creators`, `main.creators`, or `biz.creators`.
    import re
    prefixes = "|".join(re.escape(p) for p in ("sqlite", "main", schema_name) if p)
    return re.sub(rf"\b(?:{prefixes})\.", "", sql, flags=re.IGNORECASE)


def execute_sqlite_readonly(
    raw_sql: str,
    db_path: Path,
    settings: Settings,
    allowed_tables: set[str] | None = None,
) -> tuple[SqlExecutionResult, list[str]]:
    """Validate and execute read-only SQL against the organizer's SQLite DB, returning exact [SQL: table:pk] citations."""
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")

    table_list = list_sqlite_tables(db_path)
    allowed = allowed_tables or set(table_list)
    normalized_sql = _strip_schema_prefix_for_sqlite(raw_sql, settings.sql_schema_name)
    sqlite_sql = validate_read_only_sql(
        normalized_sql,
        allowed_tables=allowed,
        schema_name=settings.sql_schema_name,
    )

    wrapped_sql = f"SELECT * FROM ({sqlite_sql}) AS _readonly_query LIMIT ?"
    started = time.perf_counter()
    uri = f"file:{db_path.resolve()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=max(1.0, settings.sql_timeout_ms / 1000.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        cursor = conn.execute(wrapped_sql, (settings.max_sql_rows + 1,))
        columns = [desc[0] for desc in (cursor.description or [])]
        fetched = [dict(row) for row in cursor.fetchall()]

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    truncated = len(fetched) > settings.max_sql_rows
    rows = fetched[: settings.max_sql_rows]

    # Build exact [SQL: table_name:primary_key] citations where primary key values exist in rows.
    pk_map = get_sqlite_primary_keys(db_path)
    referenced_tables = []
    for _, tbl in _extract_table_references(sqlite_sql):
        if tbl in pk_map and tbl not in referenced_tables:
            referenced_tables.append(tbl)

    citations: list[str] = []
    for row in rows:
        matched_any = False
        for tbl in referenced_tables:
            pks = pk_map.get(tbl, [])
            if len(pks) == 1 and row.get(pks[0]) is not None:
                cite = f"[SQL: {tbl}:{row[pks[0]]}]"
                if cite not in citations:
                    citations.append(cite)
                matched_any = True
        if not matched_any and referenced_tables and not citations:
            citations.append(f"[SQL: {referenced_tables[0]}:aggregate]")

    return (
        SqlExecutionResult(
            sql=sqlite_sql,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            execution_ms=round(elapsed_ms, 2),
        ),
        citations,
    )
