from __future__ import annotations

import pytest

from src.config import get_settings


def _clear_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "GEMINI_CHAT_MODEL",
        "GEMINI_EMBEDDING_MODEL",
        "EMBEDDING_DIMENSIONS",
        "DATABASE_URL",
        "VECTOR_TABLE_NAME",
        "CHUNK_SIZE",
        "CHUNK_OVERLAP",
        "RETRIEVAL_TOP_K",
        "MAX_UPLOAD_MB",
        "SQL_SCHEMA_NAME",
        "READONLY_DATABASE_URL",
        "MAX_SQL_ROWS",
        "SQL_TIMEOUT_MS",
    ):
        monkeypatch.delenv(key, raising=False)


def test_google_api_key_takes_precedence_over_gemini_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_config_env(monkeypatch)
    monkeypatch.setenv("GOOGLE_API_KEY", "primary-key-value")
    monkeypatch.setenv("GEMINI_API_KEY", "fallback-key-value")

    settings = get_settings(env_file=None)
    assert settings.gemini_api_key == "primary-key-value"


def test_gemini_api_key_fallback_and_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_config_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "fallback-key-value")

    settings = get_settings(env_file=None)
    assert settings.gemini_api_key == "fallback-key-value"
    assert settings.chat_model == "gemini-3.8-flash"
    assert settings.embedding_model == "gemini-embedding-001"
    assert settings.embedding_dimensions == 768
    assert settings.chunk_size == 1000
    assert settings.chunk_overlap == 150
    assert settings.retrieval_top_k == 5
    assert settings.max_upload_mb == 25
    assert settings.max_upload_bytes == 25 * 1024 * 1024


def test_missing_or_placeholder_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_config_env(monkeypatch)
    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        get_settings(env_file=None)

    monkeypatch.setenv("GOOGLE_API_KEY", "replace_with_your_gemini_api_key")
    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        get_settings(env_file=None)


def test_invalid_chunk_overlap_and_table_name_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_config_env(monkeypatch)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("CHUNK_SIZE", "500")
    monkeypatch.setenv("CHUNK_OVERLAP", "500")
    with pytest.raises(ValueError, match="CHUNK_SIZE > CHUNK_OVERLAP"):
        get_settings(env_file=None)

    monkeypatch.setenv("CHUNK_OVERLAP", "100")
    monkeypatch.setenv("VECTOR_TABLE_NAME", "bad-table;drop")
    with pytest.raises(ValueError, match="VECTOR_TABLE_NAME"):
        get_settings(env_file=None)


def test_safe_database_url_redacts_password(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_config_env(monkeypatch)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://bizrag:supersecret@localhost:5432/bizrag")

    settings = get_settings(env_file=None)
    redacted = settings.safe_database_url()
    assert "supersecret" not in redacted
    assert "bizrag:***@localhost:5432/bizrag" in redacted


def test_milestone_2_sql_settings_and_schema_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_config_env(monkeypatch)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    settings = get_settings(env_file=None)
    assert settings.sql_schema_name == "biz"
    assert settings.max_sql_rows == 100
    assert settings.sql_timeout_ms == 5000

    monkeypatch.setenv("SQL_SCHEMA_NAME", "public")
    with pytest.raises(ValueError, match="distinct from 'public'"):
        get_settings(env_file=None)
