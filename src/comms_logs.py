from __future__ import annotations

import json
import re
from pathlib import Path

_LOG_EXTENSIONS = {".log", ".json", ".jsonl", ".txt"}


def _tokenize_query(query: str) -> list[str]:
    terms = [t.strip().lower() for t in re.split(r"\s+", query.strip()) if t.strip()]
    return terms


def _score_text(haystack: str, terms: list[str]) -> int:
    lowered = haystack.lower()
    return sum(1 for term in terms if term in lowered)


def search_emails_data(
    query: str,
    data_dir: Path,
    limit: int = 10,
) -> list[dict]:
    """Search emails.json and attachment text files for matching messages."""
    terms = _tokenize_query(query)
    if not terms:
        raise ValueError("Email search query cannot be empty.")

    emails_dir = data_dir / "emails"
    emails_file = emails_dir / "emails.json"
    attachments_dir = emails_dir / "attachments"

    attachment_cache: dict[str, str] = {}
    if attachments_dir.exists():
        for att in attachments_dir.iterdir():
            if att.is_file() and att.suffix.lower() in {".txt", ".md", ".csv", ".log"}:
                attachment_cache[att.name] = att.read_text(encoding="utf-8", errors="replace")

    matches: list[tuple[int, dict]] = []
    if emails_file.exists():
        records = json.loads(emails_file.read_text(encoding="utf-8"))
        for email in records:
            att_names = email.get("attachments") or []
            att_texts = [
                f"[Attachment {Path(name).name}]: {attachment_cache.get(Path(name).name, '')}"
                for name in att_names
            ]
            searchable = "\n".join(
                [
                    str(email.get("email_id", "")),
                    str(email.get("thread_id", "")),
                    str(email.get("timestamp_utc", "")),
                    str(email.get("sender", "")),
                    " ".join(email.get("recipients") or []),
                    " ".join(email.get("cc") or []),
                    str(email.get("subject", "")),
                    str(email.get("body", "")),
                    "\n".join(att_texts),
                ]
            )
            score = _score_text(searchable, terms)
            if score > 0:
                matches.append(
                    (
                        score,
                        {
                            "citation": f"[EMAIL: {email.get('email_id')}]",
                            "email_id": email.get("email_id"),
                            "thread_id": email.get("thread_id"),
                            "timestamp_utc": email.get("timestamp_utc"),
                            "sender": email.get("sender"),
                            "recipients": email.get("recipients"),
                            "cc": email.get("cc"),
                            "subject": email.get("subject"),
                            "body": str(email.get("body", ""))[:1200],
                            "attachments": att_names,
                            "attachment_excerpts": {
                                Path(name).name: attachment_cache[Path(name).name][:800]
                                for name in att_names
                                if Path(name).name in attachment_cache
                            },
                        },
                    )
                )

    matches.sort(key=lambda pair: (-pair[0], str(pair[1].get("timestamp_utc", ""))))
    return [item for _, item in matches[:limit]]


def search_slack_data(
    query: str,
    data_dir: Path,
    channel: str = "",
    limit: int = 15,
) -> list[dict]:
    """Search Slack messages joined with user and channel metadata."""
    terms = _tokenize_query(query)
    if not terms:
        raise ValueError("Slack search query cannot be empty.")

    slack_dir = data_dir / "slack"
    messages_file = slack_dir / "messages.json"
    if not messages_file.exists():
        return []

    users_by_id: dict[str, dict] = {}
    users_file = slack_dir / "users.json"
    if users_file.exists():
        for user in json.loads(users_file.read_text(encoding="utf-8")):
            users_by_id[str(user.get("user_id"))] = user

    messages = json.loads(messages_file.read_text(encoding="utf-8"))
    channel_filter = channel.strip().lstrip("#").lower()
    matches: list[tuple[int, dict]] = []

    for msg in messages:
        ch_name = str(msg.get("channel_name", ""))
        if channel_filter and channel_filter not in ch_name.lower():
            continue
        user_info = users_by_id.get(str(msg.get("user_id")), {})
        author_name = user_info.get("name") or user_info.get("display_name") or str(msg.get("user_id", ""))
        emp_id = msg.get("emp_id") or user_info.get("emp_id") or ""
        searchable = " ".join(
            [
                str(msg.get("message_id", "")),
                ch_name,
                str(msg.get("thread_ts", "")),
                str(author_name),
                str(emp_id),
                str(user_info.get("role", "")),
                str(msg.get("timestamp_utc", "")),
                str(msg.get("text", "")),
            ]
        )
        score = _score_text(searchable, terms)
        if score > 0:
            matches.append(
                (
                    score,
                    {
                        "citation": f"[SLACK: {msg.get('message_id')}]",
                        "message_id": msg.get("message_id"),
                        "channel": f"#{ch_name}",
                        "thread_ts": msg.get("thread_ts"),
                        "author": author_name,
                        "emp_id": emp_id,
                        "role": user_info.get("role"),
                        "timestamp_utc": msg.get("timestamp_utc"),
                        "text": str(msg.get("text", ""))[:1000],
                    },
                )
            )

    matches.sort(key=lambda pair: (-pair[0], str(pair[1].get("timestamp_utc", ""))))
    return [item for _, item in matches[:limit]]


def search_logs_data(
    query: str,
    data_dir: Path,
    filename: str = "",
    limit: int = 20,
) -> list[dict]:
    """Stream-search log and NDJSON files, preserving 1-based line numbers."""
    terms = _tokenize_query(query)
    if not terms:
        raise ValueError("Log search query cannot be empty.")

    logs_dir = data_dir / "logs"
    if not logs_dir.exists():
        return []

    file_filter = Path(filename.strip()).name.lower() if filename.strip() else ""
    candidates = sorted(
        p for p in logs_dir.iterdir()
        if p.is_file() and p.suffix.lower() in _LOG_EXTENSIONS and (not file_filter or file_filter in p.name.lower())
    )

    matches: list[tuple[int, dict]] = []
    for log_path in candidates:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line_no, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                score = _score_text(line, terms)
                if score > 0:
                    matches.append(
                        (
                            score,
                            {
                                "citation": f"[LOG: {log_path.name}:{line_no}]",
                                "file": log_path.name,
                                "line_number": line_no,
                                "line": line[:600],
                            },
                        )
                    )

    matches.sort(key=lambda pair: (-pair[0], pair[1]["file"], pair[1]["line_number"]))
    return [item for _, item in matches[:limit]]
