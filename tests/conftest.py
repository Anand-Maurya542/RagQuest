from __future__ import annotations

import pytest

from src.chat_assistant import clear_query_cache


@pytest.fixture(autouse=True)
def _isolate_chat_persistence_and_cache(tmp_path, monkeypatch):
    """Keep every test isolated from user chat_history.db and stale in-memory query caches."""
    monkeypatch.setenv("MWI_CHAT_HISTORY_DB", str(tmp_path / "test_chat_history.db"))
    clear_query_cache()
    yield
    clear_query_cache()
