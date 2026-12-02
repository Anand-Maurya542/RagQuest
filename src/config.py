from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus, urlsplit, urlunsplit

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SAFE_TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Settings:
    """Validated runtime configuration loaded from environment variables."""

    gemini_api_key: str
    chat_model: str
    embedding_model: str
    embedding_dimensions: int
    database_url: str
    vector_table_name: str
    chunk_size: int
    chunk_overlap: int
    retrieval_top_k: int
    max_upload_mb: int
    documents_dir: Path
    chat_fallback_models: tuple[str, ...] = ()

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def safe_database_url(self) -> str:
        """Return database URL with any password redacted for UI or logs."""
        parts = urlsplit(self.database_url)
        if "@" not in parts.netloc:
            return self.database_url
        userinfo, hostinfo = parts.netloc.rsplit("@", 1)
        if ":" in userinfo:
            user, _ = userinfo.split(":", 1)
            redacted_netloc = f"{user}:***@{hostinfo}"
        else:
            redacted_netloc = f"{userinfo}@{hostinfo}"
        return urlunsplit((parts.scheme, redacted_netloc, parts.path, parts.query, parts.fragment))


def _parse_positive_int(name: str, default: str) -> int:
    raw = os.getenv(name, default).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got '{raw}'.") from exc
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value}.")
    return value


def _parse_non_negative_int(name: str, default: str) -> int:
    raw = os.getenv(name, default).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got '{raw}'.") from exc
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value}.")
    return value


def get_settings(env_file: Path | None = PROJECT_ROOT / ".env") -> Settings:
    """Read and validate settings from environment variables and optional .env file."""
    if env_file is not None and env_file.exists():
        load_dotenv(env_file, override=False)

    api_key = (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key.startswith("replace_with_"):
        raise RuntimeError(
            "Gemini API key not set. Set GOOGLE_API_KEY (or GEMINI_API_KEY) in your .env file."
        )

    database_url = (os.getenv("DATABASE_URL") or "").strip()
    if not database_url:
        # Local development fallback matching docker-compose.yml.
        user = quote_plus(os.getenv("POSTGRES_USER", "bizrag"))
        password = quote_plus(os.getenv("POSTGRES_PASSWORD", "bizrag_dev_password"))
        host = os.getenv("POSTGRES_HOST", "localhost")
        port = os.getenv("POSTGRES_PORT", "5432")
        database = quote_plus(os.getenv("POSTGRES_DB", "bizrag"))
        database_url = f"postgresql+psycopg://{user}:{password}@{host}:{port}/{database}"

    chat_model = os.getenv("GEMINI_CHAT_MODEL", "gemini-3.8-flash").strip()
    embedding_model = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001").strip()
    if not chat_model:
        raise ValueError("GEMINI_CHAT_MODEL cannot be empty.")
    if not embedding_model:
        raise ValueError("GEMINI_EMBEDDING_MODEL cannot be empty.")

    raw_fallbacks = os.getenv(
        "GEMINI_CHAT_FALLBACK_MODELS",
        "gemini-3.5-flash,gemini-3.5-flash-lite",
    )
    fallback_models = tuple(
        m.strip()
        for m in raw_fallbacks.split(",")
        if m.strip() and m.strip() != chat_model
    )

    vector_table_name = os.getenv("VECTOR_TABLE_NAME", "document_chunks").strip()
    if not _SAFE_TABLE_NAME_RE.match(vector_table_name):
        raise ValueError(
            "VECTOR_TABLE_NAME must start with a letter or underscore and contain only "
            "letters, digits, and underscores."
        )

    chunk_size = _parse_positive_int("CHUNK_SIZE", "1000")
    chunk_overlap = _parse_non_negative_int("CHUNK_OVERLAP", "150")
    if chunk_overlap >= chunk_size:
        raise ValueError("Require CHUNK_SIZE > CHUNK_OVERLAP >= 0.")

    dimensions = _parse_positive_int("EMBEDDING_DIMENSIONS", "768")
    top_k = _parse_positive_int("RETRIEVAL_TOP_K", "5")
    max_upload_mb = _parse_positive_int("MAX_UPLOAD_MB", "25")

    return Settings(
        gemini_api_key=api_key,
        chat_model=chat_model,
        embedding_model=embedding_model,
        embedding_dimensions=dimensions,
        database_url=database_url,
        vector_table_name=vector_table_name,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        retrieval_top_k=top_k,
        max_upload_mb=max_upload_mb,
        documents_dir=PROJECT_ROOT / "data" / "documents",
        chat_fallback_models=fallback_models,
    )
