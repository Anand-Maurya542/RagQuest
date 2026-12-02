from __future__ import annotations

import hashlib
import io
import re
import sqlite3
import tempfile
from pathlib import Path

import pandas as pd
from sqlalchemy import BIGINT, BOOLEAN, DOUBLE_PRECISION, TEXT, TIMESTAMP, create_engine, text

from src.config import Settings
from src.models import StructuredTableResult

STRUCTURED_EXTENSIONS = {".csv", ".xlsx", ".db", ".sqlite", ".sqlite3"}
MANIFEST_TABLE = "_table_manifest"
_NON_IDENT_RE = re.compile(r"[^a-z0-9_]+")


def sanitize_identifier(raw: str, prefix: str = "tbl") -> str:
    """Convert an arbitrary filename, sheet, or header into a safe PostgreSQL identifier."""
    cleaned = _NON_IDENT_RE.sub("_", raw.strip().lower()).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        cleaned = prefix
    if cleaned[0].isdigit():
        cleaned = f"{prefix}_{cleaned}"
    if cleaned == MANIFEST_TABLE:
        cleaned = f"{prefix}_{cleaned}"
    return cleaned[:60]


def _dedupe_columns(columns: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    result: list[str] = []
    for idx, col in enumerate(columns, start=1):
        base = sanitize_identifier(str(col), prefix=f"col_{idx}")
        count = seen.get(base, 0) + 1
        seen[base] = count
        result.append(base if count == 1 else f"{base}_{count}")
    return result


def validate_structured_input(file_name: str, file_bytes: bytes, max_bytes: int | None = None) -> tuple[str, str]:
    clean_name = Path(file_name).name
    if not clean_name:
        raise ValueError("File name cannot be empty.")
    suffix = Path(clean_name).suffix.lower()
    if suffix not in STRUCTURED_EXTENSIONS:
        raise ValueError(
            f"Unsupported structured file type '{suffix or 'none'}'. Supported: CSV, XLSX, DB, SQLITE."
        )
    if not file_bytes:
        raise ValueError(f"'{clean_name}' is empty (0 bytes).")
    if max_bytes is not None and len(file_bytes) > max_bytes:
        size_mb = len(file_bytes) / (1024 * 1024)
        limit_mb = max_bytes / (1024 * 1024)
        raise ValueError(
            f"'{clean_name}' ({size_mb:.1f} MB) exceeds the {limit_mb:.0f} MB upload limit."
        )
    return clean_name, suffix


def _clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    df = df.dropna(how="all").copy()
    df.columns = _dedupe_columns([str(c) for c in df.columns])
    return df


def parse_structured_file(
    file_name: str,
    file_bytes: bytes,
    max_bytes: int | None = None,
) -> tuple[list[tuple[str, pd.DataFrame]], list[str], str]:
    """Parse a CSV or XLSX file into (table_name, DataFrame) pairs plus warnings and SHA-256."""
    clean_name, suffix = validate_structured_input(file_name, file_bytes, max_bytes=max_bytes)
    file_sha256 = hashlib.sha256(file_bytes).hexdigest()
    stem = Path(clean_name).stem
    warnings: list[str] = []
    tables: list[tuple[str, pd.DataFrame]] = []

    if suffix == ".csv":
        try:
            text_data = file_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"'{clean_name}' is not valid UTF-8 CSV. Save as UTF-8 CSV and retry."
            ) from exc
        df = pd.read_csv(io.StringIO(text_data))
        cleaned = _clean_dataframe(df)
        if cleaned.empty or len(cleaned.columns) == 0:
            raise ValueError(f"'{clean_name}' contains no rows or columns.")
        tables.append((sanitize_identifier(stem, prefix="tbl"), cleaned))

    elif suffix == ".xlsx":
        excel = pd.ExcelFile(io.BytesIO(file_bytes), engine="openpyxl")
        sheet_names = excel.sheet_names
        if not sheet_names:
            raise ValueError(f"'{clean_name}' has no worksheets.")
        for sheet in sheet_names:
            df = pd.read_excel(excel, sheet_name=sheet)
            cleaned = _clean_dataframe(df)
            if cleaned.empty or len(cleaned.columns) == 0:
                warnings.append(f"{clean_name} (sheet '{sheet}'): skipped empty worksheet.")
                continue
            raw_table_name = stem if len(sheet_names) == 1 else f"{stem}_{sheet}"
            tables.append((sanitize_identifier(raw_table_name, prefix="tbl"), cleaned))
        if not tables:
            raise ValueError(f"No non-empty worksheets found in '{clean_name}'.")

    else:  # .db / .sqlite / .sqlite3
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(file_bytes)
                tmp_path = Path(tmp.name)
            with sqlite3.connect(str(tmp_path)) as sconn:
                raw_tables = [
                    row[0]
                    for row in sconn.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    ).fetchall()
                ]
                if not raw_tables:
                    raise ValueError(f"'{clean_name}' contains no user tables.")
                for raw_table in raw_tables:
                    quoted = str(raw_table).replace('"', '""')
                    df = pd.read_sql_query(f'SELECT * FROM "{quoted}"', sconn)
                    cleaned = _clean_dataframe(df)
                    if cleaned.empty and len(cleaned.columns) == 0:
                        warnings.append(f"{clean_name} (table '{raw_table}'): skipped empty table.")
                        continue
                    tables.append((sanitize_identifier(str(raw_table), prefix="tbl"), cleaned))
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"'{clean_name}' is not a valid SQLite database: {exc}") from exc
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        if not tables:
            raise ValueError(f"No readable tables found in '{clean_name}'.")

    return tables, warnings, file_sha256


def _sqlalchemy_dtypes(df: pd.DataFrame) -> dict[str, object]:
    dtype_map: dict[str, object] = {}
    for col, dtype in df.dtypes.items():
        if pd.api.types.is_bool_dtype(dtype):
            dtype_map[col] = BOOLEAN()
        elif pd.api.types.is_integer_dtype(dtype):
            dtype_map[col] = BIGINT()
        elif pd.api.types.is_float_dtype(dtype):
            dtype_map[col] = DOUBLE_PRECISION()
        elif pd.api.types.is_datetime64_any_dtype(dtype):
            dtype_map[col] = TIMESTAMP()
        else:
            dtype_map[col] = TEXT()
    return dtype_map


def ensure_structured_schema(conn, schema_name: str) -> None:
    """Create the dedicated business SQL schema and manifest table if absent."""
    conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema_name}"'))
    conn.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS "{schema_name}"."{MANIFEST_TABLE}" (
                table_name TEXT PRIMARY KEY,
                source_file TEXT NOT NULL,
                file_sha256 TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                column_count INTEGER NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
    )


def load_structured_file_bytes(
    file_name: str,
    file_bytes: bytes,
    settings: Settings,
    engine=None,
) -> list[StructuredTableResult]:
    """Idempotently load CSV/XLSX tables into the dedicated PostgreSQL business schema."""
    clean_name, _ = validate_structured_input(
        file_name,
        file_bytes,
        max_bytes=settings.max_upload_bytes,
    )
    parsed_tables, warnings, file_sha256 = parse_structured_file(
        clean_name,
        file_bytes,
        max_bytes=settings.max_upload_bytes,
    )

    own_engine = engine is None
    sql_engine = engine or create_engine(settings.database_url, pool_pre_ping=True)
    schema = settings.sql_schema_name
    results: list[StructuredTableResult] = []

    try:
        with sql_engine.begin() as conn:
            ensure_structured_schema(conn, schema)

            for table_name, df in parsed_tables:
                existing_hash = conn.execute(
                    text(
                        f'SELECT file_sha256 FROM "{schema}"."{MANIFEST_TABLE}" '
                        "WHERE table_name = :table_name"
                    ),
                    {"table_name": table_name},
                ).scalar_one_or_none()

                table_exists = bool(
                    conn.execute(
                        text(
                            """
                            SELECT EXISTS (
                                SELECT 1 FROM information_schema.tables
                                WHERE table_schema = :schema AND table_name = :table_name
                            )
                            """
                        ),
                        {"schema": schema, "table_name": table_name},
                    ).scalar_one()
                )

                if existing_hash == file_sha256 and table_exists:
                    results.append(
                        StructuredTableResult(
                            source=clean_name,
                            table_name=table_name,
                            status="skipped_unchanged",
                            row_count=len(df),
                            column_count=len(df.columns),
                            warnings=[
                                *warnings,
                                f"{clean_name} -> {schema}.{table_name}: unchanged file already loaded; skipped.",
                            ],
                        )
                    )
                    continue

                df.to_sql(
                    name=table_name,
                    con=conn,
                    schema=schema,
                    if_exists="replace",
                    index=False,
                    dtype=_sqlalchemy_dtypes(df),
                    method="multi",
                    chunksize=500,
                )

                conn.execute(
                    text(
                        f"""
                        INSERT INTO "{schema}"."{MANIFEST_TABLE}"
                            (table_name, source_file, file_sha256, row_count, column_count, updated_at)
                        VALUES
                            (:table_name, :source_file, :file_sha256, :row_count, :column_count, NOW())
                        ON CONFLICT (table_name) DO UPDATE SET
                            source_file = EXCLUDED.source_file,
                            file_sha256 = EXCLUDED.file_sha256,
                            row_count = EXCLUDED.row_count,
                            column_count = EXCLUDED.column_count,
                            updated_at = NOW()
                        """
                    ),
                    {
                        "table_name": table_name,
                        "source_file": clean_name,
                        "file_sha256": file_sha256,
                        "row_count": len(df),
                        "column_count": len(df.columns),
                    },
                )

                status = "replaced" if existing_hash is not None else "loaded"
                results.append(
                    StructuredTableResult(
                        source=clean_name,
                        table_name=table_name,
                        status=status,
                        row_count=len(df),
                        column_count=len(df.columns),
                        warnings=warnings,
                    )
                )
    finally:
        if own_engine:
            sql_engine.dispose()

    return results
