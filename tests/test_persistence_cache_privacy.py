from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from streamlit.testing.v1 import AppTest

from frontend.pages.helpers import index_uploaded_files
from src.chat_assistant import (
    clear_query_cache,
    export_chat_markdown,
    get_query_cache_stats,
    log_answer_feedback,
    query_cache_scope,
    retrieve_evidence_for_question,
    stream_formatted_answer,
)
from src.chat_history import (
    clear_all_chats,
    delete_chat_session,
    load_chat_session,
    load_recent_chats,
    save_chat_session,
)
from src.config import Settings
from src.embeddings import GeminiRetrievalEmbeddings
from src.orchestrator_schemas import EvidenceRecord, QueryClassification
from src.privacy import contains_pii, redact_pii, redact_sources

APP_PATH = str(Path(__file__).resolve().parents[1] / "app.py")


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=8,
        database_url="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/business_ai",
        vector_table_name="document_chunks",
        chunk_size=1000,
        chunk_overlap=150,
        retrieval_top_k=5,
        max_upload_mb=10,
        documents_dir=tmp_path / "documents",
        data_dir=tmp_path,
    )


def _mock_status() -> dict:
    return {
        "overall_health": ("Connected", "green"),
        "ready_sources_count": 5,
        "sources": {
            "documents": {"available": True, "status": "Connected", "tone": "green", "metric": "30 docs · 278 chunks"},
            "sql": {"available": True, "status": "Connected", "tone": "green", "metric": "11 tables · 3,299 rows"},
            "logs": {"available": True, "status": "Connected", "tone": "green", "metric": "6 files · 48,000 lines"},
            "emails": {"available": True, "status": "Connected", "tone": "green", "metric": "200 emails · 2 attach"},
            "slack": {"available": True, "status": "Connected", "tone": "green", "metric": "650 msgs · 7 ch"},
        },
        "pg_health": {"connected": True, "document_count": 30, "chunk_count": 278},
        "biz_tables": [],
        "sqlite_tables": ["creators", "payouts"],
        "sqlite_rows": 3299,
    }


def test_persistent_chat_history_crud_pruning_and_app_reload(tmp_path, monkeypatch):
    db_file = tmp_path / "chat_history.db"
    monkeypatch.setenv("MWI_CHAT_HISTORY_DB", str(db_file))

    save_chat_session("c1", "First chat", [{"role": "user", "content": "Hi 1"}], max_chats=2)
    save_chat_session("c2", "Second chat", [{"role": "user", "content": "Hi 2"}], max_chats=2)
    save_chat_session("c3", "Third chat", [{"role": "user", "content": "Hi 3"}], max_chats=2)

    recent = load_recent_chats(limit=10)
    assert [c["id"] for c in recent] == ["c3", "c2"]
    assert load_chat_session("c2")["messages"][0]["content"] == "Hi 2"

    assert delete_chat_session("c2") is True
    assert load_chat_session("c2") is None
    assert clear_all_chats() == 1
    assert load_recent_chats() == []

    # Simulate two separate Streamlit browser sessions sharing the persistent DB
    monkeypatch.setattr("frontend.state.gather_live_system_status", lambda _s: _mock_status())
    monkeypatch.setattr("frontend.pages.helpers.get_store_or_error", lambda show_ui_error=False: None)
    monkeypatch.setattr(
        "src.chat_assistant.retrieve_evidence_for_question",
        lambda q, _s, history=None, vector_store=None: {
            "question": q,
            "evidence_records": [],
            "sql_result": None,
            "analysis": None,
            "errors": [],
            "tool_status": {},
        },
    )
    monkeypatch.setattr(
        "src.chat_assistant.stream_formatted_answer",
        lambda *_a, **_kw: iter(["Answer:\n• Persisted reply.\nSupporting Evidence:\n• Policy & Financial Docs: Checked."]),
    )
    monkeypatch.setattr("src.chat_assistant.generate_followup_suggestions", lambda *_a, **_kw: [])

    at1 = AppTest.from_file(APP_PATH).run(timeout=30)
    at1.chat_input[0].set_value("Persist across reload").run(timeout=30)
    assert not at1.exception
    saved_cid = at1.session_state["active_chat_id"]
    assert saved_cid and load_chat_session(saved_cid) is not None

    # Brand new AppTest session (fresh session_state) loads saved chat in sidebar and restores it on click
    at2 = AppTest.from_file(APP_PATH).run(timeout=30)
    assert not at2.exception
    assert at2.session_state["messages"] == []
    assert any(c["id"] == saved_cid for c in at2.session_state["recent_chats"])

    at2.sidebar.button(key=f"recent_chat_{saved_cid}").click().run(timeout=30)
    assert not at2.exception
    assert len(at2.session_state["messages"]) == 2
    assert at2.session_state["messages"][0]["content"] == "Persist across reload"

    # Delete button removes it from SQLite too
    at2.sidebar.button(key=f"del_chat_{saved_cid}").click().run(timeout=30)
    assert not at2.exception
    assert load_chat_session(saved_cid) is None


def test_embedding_and_query_caching_and_upload_invalidation(tmp_path, monkeypatch):
    # 1. Query embedding LRU cache
    calls = {"embed_q": 0}

    class _CountingEmbedder:
        def __init__(self, **_kwargs):
            pass

        def embed_documents(self, texts):
            return [[1.0, 0.0] for _ in texts]

        def embed_query(self, _text):
            calls["embed_q"] += 1
            return [3.0, 4.0]

    emb = GeminiRetrievalEmbeddings(
        api_key="test-key",
        model="gemini-embedding-001",
        dimensions=2,
        embedder_cls=_CountingEmbedder,
        cache_size=2,
    )
    v1 = emb.embed_query("payout exception")
    v2 = emb.embed_query("  payout exception  ")
    assert v1 == v2 and calls["embed_q"] == 1
    emb.embed_query("q2")
    emb.embed_query("q3")  # evicts 'payout exception'
    emb.embed_query("payout exception")
    assert calls["embed_q"] == 4
    assert emb.cache_stats()["size"] == 2
    emb.clear_cache()
    assert emb.cache_stats() == {"size": 0, "max_size": 2, "hits": 0, "misses": 0}

    # 2. Retrieval + Answer query cache + invalidation on new document upload
    clear_query_cache()
    cfg = _test_settings(tmp_path)
    orch_calls = {"n": 0}

    def _fake_orchestrator(q, _s, vector_store=None, synthesis_llm=None):
        orch_calls["n"] += 1
        return {
            "question": q,
            "classification": QueryClassification(route="documents", selected_tools=["documents"]),
            "document_result": None,
            "sql_result": None,
            "comms_logs_records": [],
            "evidence_records": [
                EvidenceRecord(
                    evidence_id="DOC-1",
                    source_type="document",
                    source_file="Policy.pdf",
                    source_reference="[DOC: Policy.pdf#p1]",
                    source_identifier="Policy.pdf#p1",
                    content="KYC must be VERIFIED.",
                    relevance=0.2,
                    metadata={"page": 1},
                )
            ],
            "analysis": None,
            "tools_executed": ["search_documents"],
            "tool_status": {"search_documents": "ok"},
            "final_response": "",
            "errors": [],
            "model_used": None,
        }

    monkeypatch.setattr("src.chat_assistant.run_orchestrator", _fake_orchestrator)

    s1 = retrieve_evidence_for_question("What is KYC policy?", cfg)
    s2 = retrieve_evidence_for_question("what is   KYC policy?", cfg)
    assert orch_calls["n"] == 1 and len(s1["evidence_records"]) == len(s2["evidence_records"])

    llm_calls = {"n": 0}

    def _stub_factory(*_a, **_kw):
        class _LLM:
            def stream(self, _msgs):
                llm_calls["n"] += 1
                yield SimpleNamespace(content="Answer:\n• Policy: VERIFIED.\nSupporting Evidence:\n• Policy & Financial Docs: Policy.pdf (#p1).")

        return _LLM()

    a1 = "".join(stream_formatted_answer("What is KYC policy?", s1, cfg, model_factory=_stub_factory))
    a2 = "".join(stream_formatted_answer("What is KYC policy?", s2, cfg, model_factory=_stub_factory))
    assert a1 == a2 and llm_calls["n"] == 1
    stats = get_query_cache_stats()
    assert stats["retrieval_hits"] == 1 and stats["answer_hits"] == 1

    # Scope disables cache reads cleanly
    with query_cache_scope(False):
        retrieve_evidence_for_question("What is KYC policy?", cfg)
    assert orch_calls["n"] == 2

    # Uploading a new document invalidates cached queries automatically
    class _MemStore:
        def add_documents(self, docs, ids=None):
            pass

    up = SimpleNamespace(name="new_rule.md", getvalue=lambda: b"# New Rule\nCheck threshold.\n")
    res_up, errs_up = index_uploaded_files([up], cfg, store=_MemStore(), get_doc_id_fn=lambda *_: None)
    assert not errs_up and res_up[0].status == "indexed"
    assert get_query_cache_stats()["retrieval_entries"] == 0
    assert get_query_cache_stats()["answer_entries"] == 0


def test_pii_redaction_feedback_export_and_ui_toggle(tmp_path, monkeypatch):
    sample = (
        "Email arjun.sen@mwi.in from 198.51.100.77 on transcoder v4.2.1-rc2 "
        "Section 4.2 with PAN ABCDE1234F, phone +91 9876543210, account 123456789012, "
        "file size 48219040 bytes, payout ₹4,20,000."
    )
    assert contains_pii(sample) is True
    masked = redact_pii(sample)
    assert "[REDACTED_EMAIL]" in masked and "arjun.sen@mwi.in" not in masked
    assert "[REDACTED_IP]" in masked and "198.51.100.77" not in masked
    assert "[REDACTED_PAN]" in masked and "ABCDE1234F" not in masked
    assert "[REDACTED_PHONE]" in masked and "9876543210" not in masked
    assert "[REDACTED_ACCOUNT]" in masked and "123456789012" not in masked
    # Version numbers, section numbers, and byte sizes are NOT falsely treated as IPs or bank accounts
    assert "v4.2.1-rc2" in masked
    assert "Section 4.2" in masked
    assert "48219040 bytes" in masked
    assert "₹4,20,000" in masked

    masked_fin = redact_pii(sample, mask_financials=True)
    assert "[REDACTED_AMOUNT]" in masked_fin and "₹4,20,000" not in masked_fin

    # Source metadata & excerpt redaction
    red_src = redact_sources(
        [
            {
                "id": "EM-0013",
                "type": "email",
                "title": "From arjun.sen@mwi.in",
                "timestamp": "2026-10-05T09:15:00Z",
                "meta": {"sender": "arjun.sen@mwi.in", "actor_ip": "10.42.5.50"},
                "excerpt": "Contact priya.sharma@mwi.in at 10.42.5.50",
            }
        ]
    )
    assert red_src[0]["meta"]["sender"] == "[REDACTED]"
    assert red_src[0]["meta"]["actor_ip"] == "[REDACTED]"
    assert "priya.sharma@mwi.in" not in red_src[0]["excerpt"]

    # Feedback log redacts PII by default
    fb_file = tmp_path / "feedback.jsonl"
    log_answer_feedback("Check arjun.sen@mwi.in", "Logged IP 198.51.100.77", "up", feedback_path=fb_file)
    saved_fb = fb_file.read_text(encoding="utf-8")
    assert "[REDACTED_EMAIL]" in saved_fb and "[REDACTED_IP]" in saved_fb
    assert "arjun.sen@mwi.in" not in saved_fb and "198.51.100.77" not in saved_fb

    # Transcript Markdown exporter honors mask_pii
    md_out = export_chat_markdown(
        [
            {"role": "user", "content": "Who emailed arjun.sen@mwi.in?"},
            {"role": "assistant", "content": "IP 198.51.100.77 downloaded it."},
        ],
        mask_pii=True,
    )
    assert "[REDACTED_EMAIL]" in md_out and "[REDACTED_IP]" in md_out

    # UI redact_pii toggle masks rendered text while keeping EM-0013 citation chip clickable
    monkeypatch.setenv("REDACT_PII", "1")
    monkeypatch.setattr("frontend.state.gather_live_system_status", lambda _s: _mock_status())
    monkeypatch.setattr("frontend.pages.helpers.get_store_or_error", lambda show_ui_error=False: None)
    monkeypatch.setattr(
        "src.chat_assistant.retrieve_evidence_for_question",
        lambda q, _s, history=None, vector_store=None: {
            "question": q,
            "evidence_records": [
                EvidenceRecord(
                    evidence_id="EMAIL-1",
                    source_type="email",
                    source_file="emails.json",
                    source_reference="[EMAIL: EM-0013]",
                    source_identifier="EM-0013",
                    timestamp_utc="2026-10-05T09:15:00Z",
                    content="Subject: Test\nThread: THR-1 | From: arjun.sen@mwi.in\nUTC: 2026-10-05T09:15:00Z\nBody: IP 198.51.100.77",
                    metadata={"email_id": "EM-0013", "sender": "arjun.sen@mwi.in"},
                )
            ],
            "sql_result": None,
            "analysis": None,
            "errors": [],
            "tool_status": {"search_emails_tool": "ok"},
        },
    )
    monkeypatch.setattr(
        "src.chat_assistant.stream_formatted_answer",
        lambda *_a, **_kw: iter(
            ["Answer:\n• Actor: Email arjun.sen@mwi.in from 198.51.100.77.\nSupporting Evidence:\n• Emails: EM-0013 (arjun.sen@mwi.in)."]
        ),
    )
    monkeypatch.setattr("src.chat_assistant.generate_followup_suggestions", lambda *_a, **_kw: [])

    at = AppTest.from_file(APP_PATH).run(timeout=30)
    assert at.sidebar.checkbox(key="redact_pii").value is True
    at.button(key="example_chip_0").click().run(timeout=30)
    assert not at.exception
    rendered_md = "\n".join(m.value for m in at.markdown)
    assert "[REDACTED_EMAIL]" in rendered_md and "arjun.sen@mwi.in" not in rendered_md
    assert "198.51.100.77" not in rendered_md
    assert at.button(key="ans_chip_1_email_0").label == "EM-0013"
