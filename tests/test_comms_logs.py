from __future__ import annotations

import json

from src.comms_logs import search_emails_data, search_logs_data, search_slack_data


def test_search_emails_slack_and_logs(tmp_path) -> None:
    (tmp_path / "emails" / "attachments").mkdir(parents=True)
    (tmp_path / "emails" / "attachments" / "alert.txt").write_text(
        "HDFC flagged transaction TXN-999 for CR-208.", encoding="utf-8"
    )
    (tmp_path / "emails" / "emails.json").write_text(
        json.dumps(
            [
                {
                    "email_id": "EM-0042",
                    "thread_id": "TH-10",
                    "timestamp_utc": "2026-10-15T09:00:00Z",
                    "sender": "priya@mwi.in",
                    "recipients": ["finance@mwi.in"],
                    "cc": [],
                    "subject": "Approve CR-208 payout",
                    "body": "Please release AetherStream Q3 payout.",
                    "attachments": ["alert.txt"],
                }
            ]
        ),
        encoding="utf-8",
    )

    (tmp_path / "slack").mkdir()
    (tmp_path / "slack" / "users.json").write_text(
        json.dumps([{"user_id": "U1", "emp_id": "EMP-040", "name": "Priya Sharma", "role": "VP Finance"}]),
        encoding="utf-8",
    )
    (tmp_path / "slack" / "messages.json").write_text(
        json.dumps(
            [
                {
                    "message_id": "SL-0101",
                    "channel_id": "C1",
                    "channel_name": "finance-ops",
                    "thread_ts": "1",
                    "user_id": "U1",
                    "emp_id": "EMP-040",
                    "timestamp_utc": "2026-10-15T10:00:00Z",
                    "text": "Override approved for AetherStream CR-208.",
                }
            ]
        ),
        encoding="utf-8",
    )

    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "auth_access.log").write_text(
        "2026-10-15T08:00:00Z [AUTH] emp_id=EMP-040 status=SUCCESS\n"
        "2026-10-15T09:00:00Z [AUTH] emp_id=EMP-099 status=FAILED\n",
        encoding="utf-8",
    )

    emails = search_emails_data("AetherStream TXN-999", tmp_path)
    assert len(emails) == 1
    assert emails[0]["citation"] == "[EMAIL: EM-0042]"
    assert "alert.txt" in emails[0]["attachment_excerpts"]

    slack = search_slack_data("AetherStream override", tmp_path, channel="finance-ops")
    assert len(slack) == 1
    assert slack[0]["citation"] == "[SLACK: SL-0101]"
    assert slack[0]["author"] == "Priya Sharma"

    logs = search_logs_data("EMP-099 FAILED", tmp_path, filename="auth_access.log")
    assert len(logs) == 1
    assert logs[0]["citation"] == "[LOG: auth_access.log:2]"
    assert logs[0]["line_number"] == 2
