from __future__ import annotations

import copy
import re
from typing import Any

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_IPV4_RE = re.compile(
    r"(?<![A-Za-z\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!(?:\.\d|\d))"
)
_PHONE_RE = re.compile(r"(?<![\dA-Za-z-])(?:\+91[-\s]?)?[6-9]\d{9}(?!\d)")
_ACCOUNT_LABEL_RE = re.compile(
    r"(\b(?:account|acct|passbook|a/c)\s*(?:no\.?|number|id)?\s*[:#=-]?\s*)(\d{9,18})\b",
    re.IGNORECASE,
)
_LONG_DIGIT_RE = re.compile(r"(?<![\d.])\b\d{12,18}\b(?!\s*bytes\b)(?![\d.])", re.IGNORECASE)
_INR_AMOUNT_RE = re.compile(r"(?:₹|INR)\s*\d[\d,]*(?:\.\d+)?", re.IGNORECASE)

_SENSITIVE_META_KEYS = {"sender", "recipients", "cc", "actor_ip", "workstation_ip", "email", "phone", "pan"}


def redact_pii(text: str, mask_financials: bool = False) -> str:
    """Mask emails, IPv4 addresses, Indian PAN IDs, phones, bank accounts, and optionally ₹ amounts."""
    if not text:
        return ""
    masked = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    masked = _PAN_RE.sub("[REDACTED_PAN]", masked)
    masked = _IPV4_RE.sub("[REDACTED_IP]", masked)
    masked = _PHONE_RE.sub("[REDACTED_PHONE]", masked)
    masked = _ACCOUNT_LABEL_RE.sub(r"\1[REDACTED_ACCOUNT]", masked)
    masked = _LONG_DIGIT_RE.sub("[REDACTED_ACCOUNT]", masked)
    if mask_financials:
        masked = _INR_AMOUNT_RE.sub("[REDACTED_AMOUNT]", masked)
    return masked


def contains_pii(text: str) -> bool:
    """Return True if text contains any recognized PII pattern."""
    if not text:
        return False
    return redact_pii(text, mask_financials=False) != text


def _redact_value(val: Any, mask_financials: bool = False) -> Any:
    if isinstance(val, str):
        return redact_pii(val, mask_financials=mask_financials)
    if isinstance(val, list):
        return [_redact_value(v, mask_financials=mask_financials) for v in val]
    if isinstance(val, dict):
        return {k: _redact_value(v, mask_financials=mask_financials) for k, v in val.items()}
    return val


def redact_source_record(source: dict[str, Any], mask_financials: bool = False) -> dict[str, Any]:
    """Return a deep copy of a structured source dictionary with PII masked across text & metadata."""
    cleaned = copy.deepcopy(source)
    for field in ("title", "excerpt"):
        if isinstance(cleaned.get(field), str):
            cleaned[field] = redact_pii(cleaned[field], mask_financials=mask_financials)
    meta = cleaned.get("meta")
    if isinstance(meta, dict):
        for mk, mv in list(meta.items()):
            if mk in _SENSITIVE_META_KEYS:
                if isinstance(mv, list):
                    meta[mk] = ["[REDACTED]" for _ in mv]
                elif mv:
                    meta[mk] = "[REDACTED]"
            else:
                meta[mk] = _redact_value(mv, mask_financials=mask_financials)
    return cleaned


def redact_sources(sources: list[dict[str, Any]], mask_financials: bool = False) -> list[dict[str, Any]]:
    """Redact PII across a list of structured source records without mutating session data."""
    return [redact_source_record(s, mask_financials=mask_financials) for s in (sources or [])]
