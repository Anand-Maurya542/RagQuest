from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from streamlit.testing.v1 import AppTest

from src.chat_assistant import (
    ANSWER_PROMPT_TEMPLATE,
    _expand_email_threads,
    _expand_slack_threads,
    build_answer_prompt,
    build_retrieval_question,
    build_structured_sources,
    extract_answer_citations,
    format_answer_markdown,
    format_conversation_history,
    format_evidence_chunks,
    format_retrieval_debug_report,
    generate_followup_suggestions,
    log_answer_feedback,
    resolve_citations_in_text,
    split_answer_and_evidence,
    stream_formatted_answer,
)
from src.config import Settings
from src.models import TableSchemaInfo
from src.orchestrator_schemas import EvidenceAnalysis, EvidenceRecord, SqlQueryOutput

APP_PATH = str(Path(__file__).resolve().parents[1] / "app.py")


def _mock_sys_status(logs_available: bool = True) -> dict:
    return {
        "overall_health": ("Connected" if logs_available else "Degraded", "green" if logs_available else "amber"),
        "ready_sources_count": 5 if logs_available else 4,
        "sources": {
            "documents": {"available": True, "status": "Connected", "tone": "green", "metric": "30 docs · 278 chunks"},
            "sql": {"available": True, "status": "Connected", "tone": "green", "metric": "11 tables · 3,299 rows"},
            "logs": {
                "available": logs_available,
                "status": "Connected" if logs_available else "Unavailable",
                "tone": "green" if logs_available else "red",
                "metric": "6 files · 48,000 lines" if logs_available else "0 files · 0 lines",
            },
            "emails": {"available": True, "status": "Connected", "tone": "green", "metric": "200 emails · 2 attach"},
            "slack": {"available": True, "status": "Connected", "tone": "green", "metric": "650 msgs · 7 ch"},
        },
        "pg_health": {
            "connected": True,
            "pgvector_enabled": True,
            "document_count": 30,
            "chunk_count": 278,
            "sources": [{"source": "Cloud_Configuration_Standard.pdf", "file_type": "pdf", "chunk_count": 4}],
            "error": None,
        },
        "biz_tables": [
            TableSchemaInfo(table_name="creators", row_count=120, columns=[("creator_id", "TEXT")], sample_rows=[{"creator_id": "CR-208"}])
        ],
        "biz_error": None,
        "sqlite_tables": ["creators", "payouts", "employees"],
        "sqlite_rows": 3299,
        "five_error": None,
    }


def test_build_answer_prompt_and_format_evidence_chunks_unit():
    records = [
        EvidenceRecord(
            evidence_id="DOC-1",
            source_type="document",
            source_file="Cloud_Configuration_Standard.pdf",
            source_reference="[DOC: Cloud_Configuration_Standard.pdf#p2]",
            content="Section 4.2 prohibits public-read ACLs on staging buckets.",
            metadata={"page": 2},
        ),
        EvidenceRecord(
            evidence_id="EMAIL-1",
            source_type="email",
            source_file="emails.json",
            source_reference="[EMAIL: EM-0013]",
            timestamp_utc="2026-10-05T09:15:00Z",
            content="Subject: Payout\nBody: Please release CR-208 payout.",
            metadata={"email_id": "EM-0013", "sender": "arjun.sen@mwi.in"},
        ),
        EvidenceRecord(
            evidence_id="SLACK-1",
            source_type="slack",
            source_file="messages.json",
            source_reference="[SLACK: SL-0158]",
            timestamp_utc="2026-09-19T12:10:00Z",
            content="#creator-partnerships (C1) | Sanjana [EMP-014, Ops] @ 2026-09-19T12:10:00Z:\nCR-208 PAN blurry.",
            metadata={"message_id": "SL-0158", "channel": "#creator-partnerships", "author": "Sanjana", "emp_id": "EMP-014"},
        ),
        EvidenceRecord(
            evidence_id="LOG-1",
            source_type="log",
            source_file="cloud_acl_audit.json",
            source_reference="[LOG: cloud_acl_audit.json:7108]",
            timestamp_utc="2026-11-10T14:22:18Z",
            content="PUT_BUCKET_ACL public-read s3://mwi-staging-webrtc-sdk-01",
            metadata={"line_number": 7108},
        ),
    ]
    sql_res = SqlQueryOutput(
        status="ok",
        question="payouts",
        sql="SELECT c.creator_id, c.kyc_status, p.payout_id, p.net_inr FROM creators c JOIN payouts p ON c.creator_id=p.creator_id",
        table_names=["creators", "payouts"],
        columns=["creator_id", "kyc_status", "payout_id", "net_inr"],
        rows=[{"creator_id": "CR-208", "kyc_status": "PENDING", "payout_id": "PAY-8801", "net_inr": 420000.0}],
        row_count=1,
        row_citations=["[SQL: creators:CR-208]", "[SQL: payouts:PAY-8801]"],
    )

    ev_text = format_evidence_chunks(records, sql_result=sql_res)
    assert "[DOC Cloud_Configuration_Standard.pdf #p2]" in ev_text
    assert "[SQL creators:CR-208 | payouts:PAY-8801] creator_id='CR-208'" in ev_text
    assert "[EMAIL EM-0013 | 2026-10-05T09:15:00Z | arjun.sen@mwi.in]" in ev_text
    assert "[SLACK SL-0158 | #creator-partnerships | 2026-09-19]" in ev_text
    assert "[LOG cloud_acl_audit.json line 7108]" in ev_text

    prompt = build_answer_prompt("Which creator?", ev_text, "User: Hello")
    assert "Conversation so far (for resolving references only):\nUser: Hello" in prompt
    assert "Question:\nWhich creator?" in prompt
    assert "EXAMPLE 1" in prompt and "EXAMPLE 2" in prompt

    hist_str = format_conversation_history([{"role": "user", "content": "Q1"}, {"role": "assistant", "content": "A1"}])
    assert "User: Q1" in hist_str and "Assistant: A1" in hist_str
    ret_q = build_retrieval_question("Which of those broke policy?", [{"role": "user", "content": "Q1"}, {"role": "assistant", "content": "A1 CR-208"}])
    assert "CR-208" in ret_q and "Which of those broke policy?" in ret_q

    chips = extract_answer_citations("See Cloud_Configuration_Standard.pdf (#p2), creators:CR-208, PAY-8801, EM-0013, SL-0158, cloud_acl_audit.json (line 7108).")
    labels = {c["label"]: c["source_type"] for c in chips}
    assert labels["EM-0013"] == "email"
    assert labels["SL-0158"] == "slack"
    assert labels["CR-208"] == "sql"
    assert labels["PAY-8801"] == "sql"
    assert labels["Cloud_Configuration_Standard.pdf #p2"] == "document"

    # PASS 2 structured sources + citation resolver + unverified IDs + range expansion
    structured = build_structured_sources(records, sql_result=sql_res)
    by_id = {s["id"]: s for s in structured}
    assert by_id["CR-208"]["type"] == "sql" and by_id["CR-208"]["meta"]["table"] == "creators"
    assert by_id["PAY-8801"]["type"] == "sql" and by_id["PAY-8801"]["meta"]["table"] == "payouts"
    assert by_id["EM-0013"]["type"] == "email" and by_id["EM-0013"]["meta"]["sender"] == "arjun.sen@mwi.in"
    assert by_id["SL-0158"]["type"] == "slack" and by_id["SL-0158"]["meta"]["channel"] == "#creator-partnerships"
    assert by_id["cloud_acl_audit.json:7108"]["type"] == "log" and by_id["cloud_acl_audit.json:7108"]["meta"]["lines"] == 7108
    assert by_id["Cloud_Configuration_Standard.pdf#p2"]["type"] == "doc" and by_id["Cloud_Configuration_Standard.pdf#p2"]["meta"]["page"] == 2

    resolved = resolve_citations_in_text(
        "Check Cloud_Configuration_Standard.pdf (#p2), CR-208, PAY-8801, EM-0013, EM-9999, "
        "SL-0158–SL-0159, cloud_acl_audit.json line 7108, and INC-9999-999.",
        structured,
    )
    res_map = {c["label"]: c for c in resolved}
    assert res_map["CR-208"]["verified"] is True
    assert res_map["PAY-8801"]["verified"] is True
    assert res_map["EM-0013"]["verified"] is True
    assert res_map["cloud_acl_audit.json line 7108"]["verified"] is True
    assert res_map["SL-0158–SL-0159"]["ids"] == ["SL-0158", "SL-0159"]
    assert res_map["SL-0158–SL-0159"]["verified"] is True
    assert res_map["SL-0158–SL-0159"]["missing_ids"] == ["SL-0159"]
    assert res_map["EM-9999"]["verified"] is False
    assert res_map["INC-9999-999"]["verified"] is False


def test_format_answer_markdown_samples_emails_and_slack_channels(tmp_path):
    sample_1 = (
        "Answer:\n"
        "• Creator: AetherStream (CR-208) failed onboarding.\n"
        "• Amount Paid: ₹4,20,000 net via PAY-8801.\n"
        "• Approved By: Priya Sharma (EMP-040).\n"
        "Supporting Evidence:\n"
        "• Policy & Financial Docs: MWI_Creator_Monetization_Policy_v4.pdf (#p1–#p3).\n"
        "• SQLite Database: creators:CR-208 and payouts:PAY-8801.\n"
        "• Emails: EM-0013 (09:15:00Z, arjun.sen@mwi.in) and EM-0014 (priya.sharma@mwi.in).\n"
        "• Slack Logs: SL-0158–SL-0159 (Sept 19, #creator-partnerships) and ##infra-alerts."
    )
    sample_2 = (
        "Answer:\n"
        "• Exposed Bucket: s3://mwi-staging-webrtc-sdk-01.\n"
        "• Files Inside: webrtc_sdk_v3_internal.tar.gz and payout_ledger_q3_2026.csv.\n"
        "• Security Standard Violated: Section 4.2 of Cloud_Configuration_Standard.pdf (#p2).\n"
        "Supporting Evidence:\n"
        "• Policy Document: Cloud_Configuration_Standard.pdf (#p2).\n"
        "• Cloud Audit Log: cloud_acl_audit.json (line 7108, lines 7219–7268).\n"
        "• Slack & Emails: SL-0318, EM-0041."
    )

    ans_1, ev_1, cnt_1 = split_answer_and_evidence(sample_1)
    assert cnt_1 == 4
    md_ans_1 = format_answer_markdown(ans_1)
    md_ev_1 = format_answer_markdown(ev_1)
    assert "- Creator: AetherStream (CR-208)" in md_ans_1
    assert "•" not in md_ans_1
    assert "- Policy & Financial Docs:" in md_ev_1
    assert "- SQLite Database:" in md_ev_1
    assert "- Emails:" in md_ev_1
    assert "- Slack Logs:" in md_ev_1
    assert "`arjun.sen@mwi.in`" in md_ev_1
    assert "`priya.sharma@mwi.in`" in md_ev_1
    assert "`#creator-partnerships`" in md_ev_1
    assert "`#infra-alerts`" in md_ev_1
    assert "##infra-alerts" not in md_ev_1
    assert "(#p1–#p3)" in md_ev_1

    ans_2, ev_2, cnt_2 = split_answer_and_evidence(sample_2)
    assert cnt_2 == 3
    md_ans_2 = format_answer_markdown(ans_2)
    md_ev_2 = format_answer_markdown(ev_2)
    assert "- Exposed Bucket: s3://mwi-staging-webrtc-sdk-01." in md_ans_2
    assert "- Policy Document:" in md_ev_2
    assert "- Cloud Audit Log: cloud_acl_audit.json" in md_ev_2
    assert "- Slack & Emails:" in md_ev_2

    # Variant header & '*' bullets still keep every evidence bullet intact
    variant = "**Answer**:\n* First point.\n**Supporting Evidence**:\n* Policy & Docs: File.pdf\n* SQLite: creators:CR-1\n* Emails: EM-1"
    v_ans, v_ev, v_cnt = split_answer_and_evidence(variant)
    assert v_cnt == 3 and "First point." in format_answer_markdown(v_ans)
    v_ev_md = format_answer_markdown(v_ev)
    assert "- Policy & Docs:" in v_ev_md and "- SQLite:" in v_ev_md and "- Emails:" in v_ev_md

    # Followup generator and feedback logging unit tests
    cfg = Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/business_ai",
        vector_table_name="document_chunks",
        chunk_size=1000,
        chunk_overlap=150,
        retrieval_top_k=5,
        max_upload_mb=10,
        documents_dir=tmp_path,
    )

    class _JsonFollowupLLM:
        def invoke(self, _msgs):
            return SimpleNamespace(content='["Which policy did EMP-040 waive?", "Are other creators PENDING?"]')

    class _BrokenFollowupLLM:
        def invoke(self, _msgs):
            raise RuntimeError("Rate limit")

    assert generate_followup_suggestions("Q1", sample_1, cfg, model_factory=lambda *a, **kw: _JsonFollowupLLM()) == [
        "Which policy did EMP-040 waive?",
        "Are other creators PENDING?",
    ]
    assert generate_followup_suggestions("Q1", sample_1, cfg, model_factory=lambda *a, **kw: _BrokenFollowupLLM()) == []

    fb_file = tmp_path / "feedback.jsonl"
    log_answer_feedback("Q1", sample_1, "up", feedback_path=fb_file)
    saved_line = fb_file.read_text(encoding="utf-8").strip()
    assert '"rating": "up"' in saved_line and '"question": "Q1"' in saved_line


def test_retrieval_debug_logging_thread_expansion_and_prompt_rules(tmp_path, caplog, monkeypatch):
    # Prompt rules + intact Example 1 and Example 2
    assert "EXAMPLE 1" in ANSWER_PROMPT_TEMPLATE
    assert "EXAMPLE 2" in ANSWER_PROMPT_TEMPLATE
    assert "bold direct answer under 20 words" in ANSWER_PROMPT_TEMPLATE
    assert "Use the terms the question uses" in ANSWER_PROMPT_TEMPLATE

    # Thread expansion: EM-0013 alongside EM-0014; SL-0159 alongside SL-0158
    (tmp_path / "emails").mkdir(parents=True, exist_ok=True)
    (tmp_path / "emails" / "emails.json").write_text(
        '[{"email_id":"EM-0013","thread_id":"THR-0004","subject":"Waiver","sender":"arjun@mwi.in","recipients":["priya@mwi.in"],"timestamp_utc":"2026-09-19T09:15:00Z","body":"OCR failed.","attachments":[]},'
        '{"email_id":"EM-0014","thread_id":"THR-0004","subject":"Re: Waiver","sender":"priya@mwi.in","recipients":["arjun@mwi.in"],"timestamp_utc":"2026-09-19T12:25:00Z","body":"Approved.","attachments":[]}]',
        encoding="utf-8",
    )
    em_14 = EvidenceRecord(
        evidence_id="EM-REC",
        source_type="email",
        source_file="emails.json",
        source_name="emails.json",
        source_reference="[EMAIL: EM-0014]",
        source_identifier="EM-0014",
        content="Approved",
        relevance=0.85,
        metadata={"email_id": "EM-0014", "thread_id": "THR-0004"},
    )
    added_emails = _expand_email_threads([em_14], tmp_path)
    assert [r.source_identifier for r in added_emails] == ["EM-0013"]

    (tmp_path / "slack").mkdir(parents=True, exist_ok=True)
    (tmp_path / "slack" / "channels.json").write_text('[{"channel_id":"CH-1","name":"creator-partnerships"}]', encoding="utf-8")
    (tmp_path / "slack" / "users.json").write_text('[{"emp_id":"EMP-040","name":"Priya Sharma","role":"Finance"}]', encoding="utf-8")
    (tmp_path / "slack" / "messages.json").write_text(
        '[{"message_id":"SL-0158","channel_id":"CH-1","thread_ts":"2026-09-19T12:10:00Z","emp_id":"EMP-040","timestamp_utc":"2026-09-19T12:10:00Z","text":"Please approve"},'
        '{"message_id":"SL-0159","channel_id":"CH-1","thread_ts":"2026-09-19T12:10:00Z","emp_id":"EMP-040","timestamp_utc":"2026-09-19T12:15:00Z","is_thread_reply":true,"text":"30% cut + Diwali rush"}]',
        encoding="utf-8",
    )
    sl_158 = EvidenceRecord(
        evidence_id="SL-REC",
        source_type="slack",
        source_file="messages.json",
        source_name="messages.json",
        source_reference="[SLACK: SL-0158]",
        source_identifier="SL-0158",
        content="Please approve",
        relevance=0.90,
        metadata={"message_id": "SL-0158", "channel_id": "CH-1", "thread_ts": "2026-09-19T12:10:00Z"},
    )
    added_slack = _expand_slack_threads([sl_158], tmp_path)
    assert [r.source_identifier for r in added_slack] == ["SL-0159"]

    # Debug logging via format_retrieval_debug_report + DEBUG_RETRIEVAL=1
    report = format_retrieval_debug_report("Q1", [em_14, *added_slack], prompt_len=4321)
    assert "total_chunks=2" in report and "final_prompt_len=4321" in report
    assert "type=email id=EM-0014 score=0.85" in report
    assert "type=slack id=SL-0159" in report

    monkeypatch.setenv("DEBUG_RETRIEVAL", "1")
    cfg = Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/business_ai",
        vector_table_name="document_chunks",
        chunk_size=1000,
        chunk_overlap=150,
        retrieval_top_k=5,
        max_upload_mb=10,
        documents_dir=tmp_path,
    )

    class _StubLLM:
        def stream(self, _msgs):
            yield SimpleNamespace(content="Answer:\n• **Done.**\nSupporting Evidence:\n• Emails: EM-0014.")

    with caplog.at_level("WARNING", logger="mwi.retrieval_debug"):
        out = "".join(
            stream_formatted_answer(
                "Q1",
                {"evidence_records": [em_14], "sql_result": None},
                cfg,
                model_factory=lambda *a, **kw: _StubLLM(),
            )
        )
    assert "Done." in out
    assert "[RETRIEVAL_DEBUG]" in caplog.text and "final_prompt_len=" in caplog.text


def test_chat_ui_empty_state_minimal_sidebar_no_tabs(monkeypatch):
    monkeypatch.setattr("frontend.state.gather_live_system_status", lambda _s: _mock_sys_status(logs_available=True))

    at = AppTest.from_file(APP_PATH).run(timeout=30)
    assert not at.exception
    assert len(at.tabs) == 0
    assert len(at.radio) == 0

    sidebar_md = " ".join(m.value for m in at.sidebar.markdown)
    assert "MWI Intelligence" in sidebar_md
    assert "5/5 sources connected" in sidebar_md
    assert at.sidebar.button(key="new_chat_btn").label == "New chat"
    assert [m.label for m in at.sidebar.metric] == ["Docs", "Chunks", "Tables"]
    upload_exps = [exp for exp in at.sidebar.expander if exp.label == "Upload documents"]
    assert len(upload_exps) == 1 and upload_exps[0].proto.expanded is False
    assert at.sidebar.button(key="index_uploaded_docs_btn").label == "Index uploaded files"
    assert at.sidebar.button(key="reindex_docs_dir_btn").label == "Re-index data/documents"
    settings_exps = [exp for exp in at.sidebar.expander if exp.label == "Settings"]
    assert len(settings_exps) == 1 and settings_exps[0].proto.expanded is False
    assert at.sidebar.checkbox(key="debug_retrieval").label == "Debug retrieval logging"

    btn_labels = [b.label for b in at.button]
    assert "Which creator received a major Q3 payout despite failing mandatory onboarding requirements? How much was paid, and who approved it?" in btn_labels
    assert "Which cloud storage bucket caused the PII and SDK exposure? What files were inside it, and which security standard did it violate?" in btn_labels


def test_chat_ui_chip_click_followup_context_streaming_and_new_chat(monkeypatch, tmp_path):
    captured_histories: list[list[dict]] = []

    def _mock_retrieve(question, _settings, history=None, vector_store=None):
        captured_histories.append(list(history or []))
        return {
            "question": question,
            "evidence_records": [
                EvidenceRecord(
                    evidence_id="EMAIL-1",
                    source_type="email",
                    source_file="emails.json",
                    source_reference="[EMAIL: EM-0013]",
                    timestamp_utc="2026-10-05T09:15:00Z",
                    content="Exception approval for CR-208.",
                    metadata={"email_id": "EM-0013", "sender": "arjun.sen@mwi.in"},
                )
            ],
            "sql_result": SqlQueryOutput(
                status="ok",
                question=question,
                table_names=["creators", "payouts"],
                columns=["creator_id", "payout_id"],
                rows=[{"creator_id": "CR-208", "payout_id": "PAY-8801"}],
                row_count=1,
                row_citations=["[SQL: creators:CR-208]", "[SQL: payouts:PAY-8801]"],
            ),
            "analysis": EvidenceAnalysis(),
            "errors": [],
            "tool_status": {"search_emails": "ok", "query_business_database": "ok"},
        }

    def _mock_stream(question, _state, _settings, history=None, **_kwargs):
        if "reinstated" in question.lower():
            assert len(history or []) >= 2
            yield "Answer:\n• Reinstated Creator: CR-512 after 7-day suspension.\n"
            yield "Supporting Evidence:\n• Slack Logs: SL-0512 in #creator-partnerships confirms outcome."
        else:
            yield "Answer:\n• Creator: AetherStream (CR-208), payout PAY-8801 approved by EMP-040.\n"
            yield "Supporting Evidence:\n• Emails: EM-0013 (arjun.sen@mwi.in) requested release."

    feedback_calls: list[tuple[str, str]] = []
    monkeypatch.setattr("frontend.state.gather_live_system_status", lambda _s: _mock_sys_status(logs_available=True))
    monkeypatch.setattr("frontend.pages.helpers.get_store_or_error", lambda show_ui_error=False: None)
    monkeypatch.setattr("src.chat_assistant.retrieve_evidence_for_question", _mock_retrieve)
    monkeypatch.setattr("src.chat_assistant.stream_formatted_answer", _mock_stream)
    monkeypatch.setattr(
        "src.chat_assistant.generate_followup_suggestions",
        lambda q, *_a, **_kw: ["Which of those were reinstated?", "What did the audit log show?"] if "reinstated" not in q.lower() else [],
    )
    monkeypatch.setattr(
        "src.chat_assistant.log_answer_feedback",
        lambda q, a, r: feedback_calls.append((q, r)) or (tmp_path / "feedback.jsonl"),
    )

    at = AppTest.from_file(APP_PATH).run(timeout=30)
    at.button(key="example_chip_0").click().run(timeout=30)
    assert not at.exception
    assert len(at.session_state["messages"]) == 2
    assert "CR-208" in at.session_state["messages"][1]["content"]
    assert any(exp.label == "Evidence · 1 source types" and exp.proto.expanded is False for exp in at.expander)
    assert any("mwi-section-divider" in m.value for m in at.markdown)
    # Message actions and follow-up chips must render visibly below the card content
    assert at.button(key="copy_btn_1").label == "Copy"
    assert at.button(key="regen_btn_1").label == "Regenerate"
    assert at.button(key="fb_down_1").label == "👎"
    assert len([b for b in at.button if str(b.key).startswith("followup_chip_1_")]) == 2
    # Emails must be wrapped in inline code so Markdown does not auto-link them
    assert any("`arjun.sen@mwi.in`" in m.value for m in at.markdown)

    # Thumbs-up action logs feedback
    at.button(key="fb_up_1").click().run(timeout=30)
    assert not at.exception
    assert feedback_calls and feedback_calls[0][1] == "up"

    # Clicking follow-up chip sends it as next user message with prior history
    at.button(key="followup_chip_1_0").click().run(timeout=30)
    assert not at.exception
    assert len(at.session_state["messages"]) == 4
    assert len(captured_histories[-1]) == 2
    assert "SL-0512" in at.session_state["messages"][3]["content"]
    assert any("`#creator-partnerships`" in m.value for m in at.markdown)

    # Clicking New chat resets history, while Sidebar Recent chats lets user reload it
    at.sidebar.button(key="new_chat_btn").click().run(timeout=30)
    assert not at.exception
    assert at.session_state["messages"] == []
    assert len(at.session_state["recent_chats"]) == 1
    recent_btns = [b for b in at.sidebar.button if str(b.key).startswith("recent_chat_")]
    assert recent_btns
    recent_btns[0].click().run(timeout=30)
    assert not at.exception
    assert len(at.session_state["messages"]) == 4


def test_chat_ui_error_retry_and_partial_limitations_note(monkeypatch):
    calls = {"n": 0}

    def _flaky_retrieve(question, _settings, history=None, vector_store=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota hit")
        return {
            "question": question,
            "evidence_records": [],
            "sql_result": None,
            "analysis": EvidenceAnalysis(missing_information=["Audit archive for Q1 is offline."]),
            "errors": [],
            "tool_status": {"search_documents": "ok"},
        }

    def _ok_stream(*_args, **_kwargs):
        yield "Answer:\n• Outcome: UNAVAILABLE due to missing Q1 archive.\nSupporting Evidence:\n• Policy & Financial Docs: Checked index."

    monkeypatch.setattr("frontend.state.gather_live_system_status", lambda _s: _mock_sys_status(logs_available=True))
    monkeypatch.setattr("frontend.pages.helpers.get_store_or_error", lambda show_ui_error=False: None)
    monkeypatch.setattr("src.chat_assistant.retrieve_evidence_for_question", _flaky_retrieve)
    monkeypatch.setattr("src.chat_assistant.stream_formatted_answer", _ok_stream)
    monkeypatch.setattr("src.chat_assistant.generate_followup_suggestions", lambda *_a, **_kw: [])

    at = AppTest.from_file(APP_PATH).run(timeout=30)
    at.chat_input[0].set_value("Test transient rate limit").run(timeout=30)
    assert not at.exception
    assert any("429" in w.value for w in at.warning)

    retry_btns = [b for b in at.button if str(b.key).startswith("retry_btn_")]
    assert retry_btns
    retry_btns[0].click().run(timeout=30)
    assert not at.exception
    assert len(at.session_state["messages"]) == 2
    assert at.session_state["messages"][1].get("is_error") is None
    assert any("Some data was unavailable" in m.value for m in at.markdown)
    assert any(exp.label == "Details" and exp.proto.expanded is False for exp in at.expander)


def test_document_upload_persistence_and_index_helper(tmp_path, monkeypatch):
    from frontend.pages.helpers import (
        index_documents_folder,
        index_uploaded_files,
        save_uploaded_to_dir,
    )
    from src.config import Settings
    from src.ingestion import validate_file_input

    cfg = Settings(
        gemini_api_key="test-key",
        chat_model="gemini-3.8-flash",
        embedding_model="gemini-embedding-001",
        embedding_dimensions=768,
        database_url="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/business_ai",
        vector_table_name="document_chunks",
        chunk_size=1000,
        chunk_overlap=150,
        retrieval_top_k=5,
        max_upload_mb=10,
        documents_dir=tmp_path / "documents",
        data_dir=tmp_path,
    )
    fake_upload = SimpleNamespace(name="../malicious_dir/sop_test.md", getvalue=lambda: b"# SOP Test\nRule 1\n")
    saved_path, raw = save_uploaded_to_dir(fake_upload, cfg.documents_dir, validate_file_input, cfg)
    assert saved_path.name == "sop_test.md"
    assert saved_path.exists()
    assert raw == b"# SOP Test\nRule 1\n"

    # Shared upload + folder helpers with fake vector store (index, unchanged skip, replace, offline DB error)
    class _FakeStore:
        def __init__(self):
            self.added: list[tuple[list, list[str]]] = []
            self.deleted: list[dict] = []

        def add_documents(self, docs, ids=None):
            self.added.append((docs, list(ids or [])))

        def delete(self, filter=None):
            self.deleted.append(filter or {})

    fake_store = _FakeStore()
    recorded_ids: dict[str, str] = {}
    up1 = SimpleNamespace(name="policy_new.md", getvalue=lambda: b"# Policy New\nRequirement A\n")
    res_1, errs_1 = index_uploaded_files(
        [up1],
        cfg,
        store=fake_store,
        get_doc_id_fn=lambda name, _s: recorded_ids.get(name),
    )
    assert not errs_1 and len(res_1) == 1 and res_1[0].status == "indexed" and res_1[0].chunk_count >= 1
    recorded_ids["policy_new.md"] = res_1[0].document_id

    # Re-uploading identical bytes skips duplicate indexing; updated bytes replace old chunks
    res_skip, errs_skip = index_uploaded_files(
        [up1],
        cfg,
        store=fake_store,
        get_doc_id_fn=lambda name, _s: recorded_ids.get(name),
    )
    assert not errs_skip and res_skip[0].status == "skipped_unchanged"

    up_changed = SimpleNamespace(name="policy_new.md", getvalue=lambda: b"# Policy New\nRequirement B updated\n")
    res_rep, errs_rep = index_uploaded_files(
        [up_changed],
        cfg,
        store=fake_store,
        get_doc_id_fn=lambda name, _s: recorded_ids.get(name),
    )
    assert not errs_rep and res_rep[0].status == "replaced"
    assert fake_store.deleted == [{"source": "policy_new.md"}]

    # Folder scan handles all saved markdown files cleanly
    dir_res, dir_errs = index_documents_folder(
        cfg,
        store=fake_store,
        get_doc_id_fn=lambda name, _s: None,
    )
    assert not dir_errs and {r.source for r in dir_res} == {"sop_test.md", "policy_new.md"}

    # Unavailable vector store returns clean actionable error without raising
    monkeypatch.setattr("frontend.pages.helpers.get_store_or_error", lambda show_ui_error=False: None)
    off_res, off_errs = index_uploaded_files([up1], cfg, store=None)
    assert not off_res and "Could not connect" in off_errs[0]

    # End-to-end AppTest sidebar Re-index click renders upload status feedback without crashing
    monkeypatch.setattr("frontend.state.gather_live_system_status", lambda _s: _mock_sys_status(logs_available=True))
    monkeypatch.setattr("src.config.get_settings", lambda: cfg)
    monkeypatch.setattr("frontend.pages.helpers.get_store_or_error", lambda show_ui_error=False: fake_store)
    monkeypatch.setattr("frontend.pages.helpers.get_indexed_document_id", lambda _n, _s: None)

    at = AppTest.from_file(APP_PATH).run(timeout=30)
    assert not at.exception
    at.sidebar.button(key="reindex_docs_dir_btn").click().run(timeout=30)
    assert not at.exception
    assert any("Indexed" in s.value for s in at.sidebar.success)


def test_chat_ui_clickable_citations_dialog_more_toggle_and_unverified(monkeypatch):
    def _mock_retrieve(question, _settings, history=None, vector_store=None):
        return {
            "question": question,
            "evidence_records": [
                EvidenceRecord(
                    evidence_id="DOC-1",
                    source_type="document",
                    source_file="Policy_v4.pdf",
                    source_reference="[DOC: Policy_v4.pdf#p2]",
                    content="KYC verification must be VERIFIED prior to disbursement.",
                    metadata={"page": 2},
                ),
                EvidenceRecord(
                    evidence_id="EMAIL-1",
                    source_type="email",
                    source_file="emails.json",
                    source_reference="[EMAIL: EM-0013]",
                    timestamp_utc="2026-10-05T09:15:00Z",
                    content="Subject: Payout Release\nBody: Releasing CR-208 payout PAY-8801.",
                    metadata={"email_id": "EM-0013", "sender": "arjun.sen@mwi.in"},
                ),
                EvidenceRecord(
                    evidence_id="SLACK-1",
                    source_type="slack",
                    source_file="messages.json",
                    source_reference="[SLACK: SL-0158]",
                    timestamp_utc="2026-09-19T12:10:00Z",
                    content="#creator-partnerships (C1) | Sanjana [EMP-014, Ops] @ 2026-09-19:\nBlurry PAN.",
                    metadata={"message_id": "SL-0158", "channel": "#creator-partnerships", "author": "Sanjana"},
                ),
                EvidenceRecord(
                    evidence_id="LOG-1",
                    source_type="log",
                    source_file="audit_acl.json",
                    source_reference="[LOG: audit_acl.json:7108]",
                    timestamp_utc="2026-11-10T14:22:18Z",
                    content="PUT_BUCKET_ACL public-read",
                    metadata={"line_number": 7108},
                ),
            ],
            "sql_result": SqlQueryOutput(
                status="ok",
                question=question,
                table_names=["creators", "payouts"],
                columns=["creator_id", "payout_id", "net_inr"],
                rows=[{"creator_id": "CR-208", "payout_id": "PAY-8801", "net_inr": 420000.0}],
                row_count=1,
                row_citations=["[SQL: creators:CR-208]", "[SQL: payouts:PAY-8801]"],
            ),
            "analysis": EvidenceAnalysis(),
            "errors": [],
            "tool_status": {"search_documents": "ok", "query_business_database": "ok"},
        }

    def _mock_stream(*_args, **_kwargs):
        # 7 citations triggers "+1 more" toggle; EM-9999 is intentionally fabricated to test unverified styling.
        yield (
            "Answer:\n"
            "• Creator CR-208 received PAY-8801 per Policy_v4.pdf (#p2) and EM-0013.\n"
            "• Context also mentions SL-0158, audit_acl.json line 7108, and invented EM-9999.\n"
            "Supporting Evidence:\n"
            "• Policy & Financial Docs: Policy_v4.pdf (#p2).\n"
            "• Emails: EM-0013 and fabricated EM-9999."
        )

    monkeypatch.setattr("frontend.state.gather_live_system_status", lambda _s: _mock_sys_status(logs_available=True))
    monkeypatch.setattr("frontend.pages.helpers.get_store_or_error", lambda show_ui_error=False: None)
    monkeypatch.setattr("src.chat_assistant.retrieve_evidence_for_question", _mock_retrieve)
    monkeypatch.setattr("src.chat_assistant.stream_formatted_answer", _mock_stream)
    monkeypatch.setattr("src.chat_assistant.generate_followup_suggestions", lambda *_a, **_kw: [])

    at = AppTest.from_file(APP_PATH).run(timeout=30)
    at.button(key="example_chip_0").click().run(timeout=30)
    assert not at.exception

    # First 6 chips visible + "+1 more" toggle button shown
    assert at.button(key="cites_toggle_1").label == "+1 more"
    at.button(key="cites_toggle_1").click().run(timeout=30)
    assert not at.exception
    assert at.button(key="cites_toggle_1").label == "Show fewer"

    # Unverified chip renders with dashed-amber marker & warning prefix
    assert any("⚠ EM-9999" in b.label for b in at.button)
    assert any("mwi-chip-unverified" in m.value for m in at.markdown)

    # Clicking verified email chip EM-0013 opens source inspection dialog without error
    at.button(key="ans_chip_1_email_0").click().run(timeout=30)
    assert not at.exception

    # Clicking Evidence inline chip opens cleanly too
    ev_btns = [b for b in at.button if str(b.key).startswith("ev_chip_1_")]
    assert ev_btns
    ev_btns[0].click().run(timeout=30)
    assert not at.exception

