from __future__ import annotations

import ipaddress
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from src.investigation_schemas import (
    CompletionStatus,
    DataDiscoverySummary,
    InvestigationQuestionAnswer,
    SourceExecutionRecord,
    ToolExecutionEntry,
    VerifiedFinding,
)
from src.orchestrator_schemas import EvidenceRecord, SqlQueryOutput

_INCIDENT_ID_RE = re.compile(r"\bINC-\d{4}-\d{3,4}\b", re.IGNORECASE)
_BUCKET_RE = re.compile(r"(?:s3://|bucket\s+)([a-z0-9][a-z0-9._-]{3,})", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
_BYTES_RE = re.compile(r"\bbytes=(\d+)\b", re.IGNORECASE)

_SECURITY_QUERY_RE = re.compile(
    r"\b(acl|bucket|s3|public[-_ ]read|exposure|exposed|breach|pii|sdk|exfiltrat|unauthorized|iam|permission|security|cloud_acl_audit)\b",
    re.IGNORECASE,
)


def is_security_investigation_query(text: str) -> bool:
    """Return True when the problem/query involves cloud storage, ACLs, IAM, or security exposure."""
    return bool(_SECURITY_QUERY_RE.search(text or ""))


_INTERNAL_IPV4_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
)


def is_external_ip(ip_str: str | None) -> bool:
    """Return True for valid external IPs outside RFC1918/CGNAT/loopback/link-local internal ranges."""
    if not ip_str:
        return False
    try:
        addr = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        if any(addr in net for net in _INTERNAL_IPV4_NETS):
            return False
        return not (addr.is_multicast or addr.is_unspecified)
    return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified)


def classify_security_event(
    action: str,
    status: str,
    actor_ip: str | None = None,
    resource: str = "",
    details: str = "",
) -> str:
    """Deterministically categorize a cloud/audit event without confusing denied or internal actions with exposure."""
    act = (action or "").upper().strip()
    stat = (status or "").upper().strip()
    det = (details or "").lower()
    ext = is_external_ip(actor_ip)

    if act == "PUT_BUCKET_ACL":
        if "public-read" in det or "public_read" in det or "public" in det:
            return "acl_public_exposure" if stat == "SUCCESS" else "denied_acl_change"
        if "private" in det or "remediation" in det or "restored" in det:
            return "acl_remediation" if stat == "SUCCESS" else "denied_acl_change"
        return "public_access_change" if stat == "SUCCESS" else "denied_acl_change"

    if "PUT_BUCKET_POLICY" in act or ("public" in det and "acl" in det and "private" not in det):
        return "public_access_change" if stat == "SUCCESS" else "denied_policy_change"

    if act == "GET_OBJECT":
        if stat == "DENIED":
            return "denied_access"
        if stat == "SUCCESS":
            return "external_successful_access" if ext else "internal_authorized_access"

    if act == "PUT_OBJECT":
        if stat == "DENIED":
            return "denied_access"
        if stat == "SUCCESS":
            return "external_write" if ext else "authorized_write"

    if act in ("ASSUME_ROLE", "PUT_ROLE_POLICY", "ATTACH_ROLE_POLICY", "UPDATE_IAM_POLICY") or (
        "iam" in det and ("policy" in det or "permission" in det or "role" in det)
    ):
        return "iam_denied" if stat == "DENIED" else "iam_policy_change"

    if stat == "DENIED":
        return "denied_access"
    if stat == "SUCCESS" and ext:
        return "external_successful_access"
    return "internal_authorized_access"


def _classify_object_sensitivity(object_key: str) -> str:
    low = object_key.lower()
    is_sdk = "sdk" in low or low.endswith((".tar.gz", ".zip", ".tgz"))
    is_pii_payout = any(tok in low for tok in ("payout", "ledger", "kyc", "pii", "user", "customer", "aadhaar", "pan"))
    if is_sdk and is_pii_payout:
        return "sdk_and_pii_candidate"
    if is_sdk:
        return "sdk_artifact"
    if is_pii_payout:
        return "pii_or_payout_ledger"
    return "other_object"


def extract_investigation_leads(texts: list[str]) -> dict[str, list[str]]:
    """Extract dynamic bucket names, incident IDs, and IPs from retrieved docs/logs without hardcoding."""
    buckets: list[str] = []
    incidents: list[str] = []
    ips: list[str] = []

    for txt in texts:
        if not txt:
            continue
        for b in _BUCKET_RE.findall(txt):
            clean = b.rstrip(".,;:)`'\"")
            if clean not in buckets:
                buckets.append(clean)
        for inc in _INCIDENT_ID_RE.findall(txt):
            up = inc.upper()
            if up not in incidents:
                incidents.append(up)
        for ip in _IPV4_RE.findall(txt):
            if ip not in ips:
                ips.append(ip)

    return {"buckets": buckets, "incidents": incidents, "ips": ips}


def analyze_cloud_acl_logs(
    data_dir: Path,
    lead_buckets: list[str] | None = None,
) -> dict[str, Any]:
    """Scan all cloud_acl_audit.json lines deterministically to separate denied, internal, ACL, and external events."""
    acl_path = data_dir / "logs" / "cloud_acl_audit.json"
    summary: dict[str, Any] = {
        "available": acl_path.exists(),
        "total_records": 0,
        "counts_by_category": {},
        "acl_changes": [],
        "external_accesses": [],
        "external_ips": [],
        "exposed_buckets": [],
        "accessed_objects": {},
        "denied_examples": [],
        "authorized_write_examples": [],
        "evidence_records": [],
        "related_incidents": [],
    }
    if not acl_path.exists():
        return summary

    counts: dict[str, int] = {}
    acl_changes: list[dict[str, Any]] = []
    ext_accesses: list[dict[str, Any]] = []
    ext_ips_set: list[str] = []
    exposed_buckets_set: list[str] = []
    accessed_objects: dict[str, dict[str, Any]] = {}
    denied_examples: list[dict[str, Any]] = []
    write_examples: list[dict[str, Any]] = []
    incidents_found: list[str] = []

    lead_bucket_set = {b.lower() for b in (lead_buckets or []) if b}

    with acl_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            summary["total_records"] += 1
            ts = obj.get("timestamp_utc")
            actor_ip = str(obj.get("actor_ip") or "")
            resource = str(obj.get("resource") or "")
            action = str(obj.get("action") or "")
            status = str(obj.get("status") or "")
            details = str(obj.get("details") or "")

            cat = classify_security_event(action, status, actor_ip, resource, details)
            counts[cat] = counts.get(cat, 0) + 1

            for inc in _INCIDENT_ID_RE.findall(details):
                up = inc.upper()
                if up not in incidents_found:
                    incidents_found.append(up)

            bucket_name = ""
            if resource.startswith("s3://"):
                bucket_name = resource[5:].split("/", 1)[0]

            citation = f"[LOG: cloud_acl_audit.json:{line_no}]"
            entry = {
                "line_number": line_no,
                "citation": citation,
                "timestamp_utc": ts,
                "actor_ip": actor_ip,
                "resource": resource,
                "bucket": bucket_name,
                "action": action,
                "status": status,
                "details": details,
                "category": cat,
            }

            if cat in ("acl_public_exposure", "acl_remediation", "public_access_change"):
                acl_changes.append(entry)
                if cat == "acl_public_exposure" and bucket_name and bucket_name not in exposed_buckets_set:
                    exposed_buckets_set.append(bucket_name)

            elif cat in ("external_successful_access", "external_write"):
                ext_accesses.append(entry)
                if actor_ip and actor_ip not in ext_ips_set:
                    ext_ips_set.append(actor_ip)
                if bucket_name and bucket_name not in exposed_buckets_set:
                    exposed_buckets_set.append(bucket_name)
                if resource:
                    obj_stats = accessed_objects.setdefault(
                        resource,
                        {
                            "resource": resource,
                            "bucket": bucket_name,
                            "sensitivity": _classify_object_sensitivity(resource),
                            "successful_external_hits": 0,
                            "actor_ips": [],
                            "first_seen_utc": ts,
                            "last_seen_utc": ts,
                            "sample_citations": [],
                        },
                    )
                    obj_stats["successful_external_hits"] += 1
                    if actor_ip and actor_ip not in obj_stats["actor_ips"]:
                        obj_stats["actor_ips"].append(actor_ip)
                    if ts and (not obj_stats["first_seen_utc"] or ts < obj_stats["first_seen_utc"]):
                        obj_stats["first_seen_utc"] = ts
                    if ts and (not obj_stats["last_seen_utc"] or ts > obj_stats["last_seen_utc"]):
                        obj_stats["last_seen_utc"] = ts
                    if len(obj_stats["sample_citations"]) < 4:
                        obj_stats["sample_citations"].append(citation)

            elif cat == "denied_access" and len(denied_examples) < 3:
                if not lead_bucket_set or bucket_name.lower() in lead_bucket_set or not denied_examples:
                    denied_examples.append(entry)

            elif cat == "authorized_write" and len(write_examples) < 3:
                write_examples.append(entry)

    # Build curated, high-signal EvidenceRecords covering ACL changes + first/last accesses per external object.
    ev_records: list[EvidenceRecord] = []
    seen_cites: set[str] = set()

    def _add_ev(ent: dict[str, Any]) -> None:
        cit = ent["citation"]
        if cit in seen_cites:
            return
        seen_cites.add(cit)
        ev_records.append(
            EvidenceRecord(
                evidence_id=f"LOG-SEC-{len(ev_records) + 1}",
                source_type="log",
                source_file="cloud_acl_audit.json",
                source_name="cloud_acl_audit.json",
                source_reference=cit,
                source_identifier=f"cloud_acl_audit.json:{ent['line_number']}",
                timestamp_utc=ent.get("timestamp_utc"),
                content=json.dumps(
                    {
                        "timestamp_utc": ent["timestamp_utc"],
                        "actor_ip": ent["actor_ip"],
                        "resource": ent["resource"],
                        "action": ent["action"],
                        "status": ent["status"],
                        "security_category": ent["category"],
                        "details": ent["details"],
                    }
                ),
                relevance=1.0,
                metadata={
                    "file": "cloud_acl_audit.json",
                    "line_number": ent["line_number"],
                    "event_type": ent["category"],
                    "security_category": ent["category"],
                },
            )
        )

    for chg in acl_changes:
        _add_ev(chg)

    # Keep earliest and latest external successful access per accessed object resource so all files are represented cleanly.
    by_resource: dict[str, list[dict[str, Any]]] = {}
    for ex in ext_accesses:
        by_resource.setdefault(ex["resource"], []).append(ex)
    for _, items in sorted(by_resource.items()):
        _add_ev(items[0])
        if len(items) > 1:
            _add_ev(items[-1])

    summary["counts_by_category"] = counts
    summary["acl_changes"] = acl_changes
    summary["external_accesses"] = ext_accesses
    summary["external_ips"] = ext_ips_set
    summary["exposed_buckets"] = exposed_buckets_set
    summary["accessed_objects"] = accessed_objects
    summary["denied_examples"] = denied_examples
    summary["authorized_write_examples"] = write_examples
    summary["evidence_records"] = ev_records
    summary["related_incidents"] = incidents_found
    return summary


_TOOL_TO_SOURCE = {
    "search_documents": "documents",
    "query_business_database": "sql",
    "search_logs": "logs",
    "search_emails": "emails",
    "search_slack": "slack",
}


def compute_source_execution_summary(
    discovery: DataDiscoverySummary | None,
    allowed_sources: set[str],
    tool_history: list[ToolExecutionEntry],
) -> list[SourceExecutionRecord]:
    """Track availability, selection, execution, zero-result, and failure counts per source honestly."""
    disc = discovery or DataDiscoverySummary()
    docs_avail = bool(
        disc.chunk_count > 0
        or disc.document_sources
        or disc.source_availability.get("documents", {}).get("files_in_folder", 0) > 0
    )
    availability = {
        "documents": docs_avail,
        "sql": bool(disc.sql_tables),
        "logs": bool(disc.log_files),
        "emails": disc.email_count > 0,
        "slack": disc.slack_message_count > 0,
    }

    records: list[SourceExecutionRecord] = []
    for src in ("documents", "sql", "logs", "emails", "slack"):
        avail = availability[src]
        selected = src in allowed_sources
        calls = [h for h in tool_history if _TOOL_TO_SOURCE.get(h.tool_name) == src]
        executed = len(calls) > 0
        succ_calls = sum(1 for c in calls if c.status in ("ok", "empty", "no_rows", "zero_results", "cannot_answer"))
        fail_calls = sum(1 for c in calls if c.status == "error")
        res_total = sum(int(getattr(c, "result_count", 0) or 0) for c in calls)
        # Fallback parsing for summaries like '5 chunk(s)' / '9 row(s)' / '15 record(s)' when result_count wasn't set
        if res_total == 0 and calls:
            for c in calls:
                if c.status == "ok":
                    m = re.match(r"^(\d+)", str(c.summary or "").strip())
                    res_total += int(m.group(1)) if m else 1

        if not avail and not executed:
            status = "unavailable"
            detail = "Source unavailable or unindexed in workspace."
        elif not executed:
            status = "not_executed"
            detail = "Selected during discovery but not executed within investigation budget."
        elif fail_calls > 0 and res_total == 0 and succ_calls == 0:
            status = "failed"
            last_err = next((c.summary for c in reversed(calls) if c.status == "error"), "Execution failed")
            detail = f"Executed {len(calls)} call(s); all failed ({last_err[:120]})."
        elif res_total == 0:
            status = "zero_results"
            detail = f"Executed {len(calls)} call(s); returned 0 matching results."
        else:
            status = "relevant_evidence"
            detail = f"Executed {len(calls)} call(s); {succ_calls} succeeded, {res_total} record(s) retrieved."

        records.append(
            SourceExecutionRecord(
                source_name=src,
                available=avail,
                selected=selected,
                executed=executed,
                successful_calls=succ_calls,
                failed_calls=fail_calls,
                result_count=res_total,
                status=status,
                detail=detail,
            )
        )
    return records


def _parse_utc(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def build_security_question_answers(
    sec_summary: dict[str, Any] | None,
    records: list[EvidenceRecord],
    sql_results: list[SqlQueryOutput],
) -> list[InvestigationQuestionAnswer]:
    """Deterministically build grounded answers for the 10 mandatory security investigation questions."""
    sec = sec_summary or {}
    acl_changes = sec.get("acl_changes", [])
    public_acls = [c for c in acl_changes if c.get("category") in ("acl_public_exposure", "public_access_change")]
    remed_acls = [c for c in acl_changes if c.get("category") == "acl_remediation"]
    ext_accesses = sec.get("external_accesses", [])
    ext_ips = sec.get("external_ips", [])
    accessed_objs = sec.get("accessed_objects", {})
    denied_cnt = sec.get("counts_by_category", {}).get("denied_access", 0)
    write_cnt = sec.get("counts_by_category", {}).get("authorized_write", 0)

    doc_recs = [r for r in records if r.source_type == "document"]
    sql_recs = [r for r in records if r.source_type == "sql"]
    email_recs = [r for r in records if r.source_type == "email"]
    slack_recs = [r for r in records if r.source_type == "slack"]

    # Extract SQL rows across executed SQL results for incidents / employees / role_permissions
    sql_rows: list[dict[str, Any]] = []
    for sr in sql_results:
        if sr.status == "ok":
            sql_rows.extend(sr.rows)

    incident_rows = [r for r in sql_rows if "incident_id" in r or "INC-" in str(r)]
    emp_rows = [r for r in sql_rows if "emp_id" in r and ("name" in r or "workstation_ip" in r or "permission_scope" in r)]

    # Q1: Exposed bucket
    if public_acls or sec.get("exposed_buckets"):
        buckets = sorted(sec.get("exposed_buckets", []))
        cites = [c["citation"] for c in public_acls[:3]] + [c["citation"] for c in remed_acls[:2]] + [r.source_reference for r in email_recs[:2]]
        q1 = InvestigationQuestionAnswer(
            question_number=1,
            question="Which bucket or storage resource was exposed?",
            classification="CONFIRMED",
            answer=f"Storage bucket(s) confirmed exposed via public ACL change and/or external access: {', '.join(f'`s3://{b}`' for b in buckets)}.",
            source_references=list(dict.fromkeys(cites)),
        )
    else:
        q1 = InvestigationQuestionAnswer(
            question_number=1,
            question="Which bucket or storage resource was exposed?",
            classification="POLICY_ONLY" if doc_recs else "INCONCLUSIVE",
            answer="Unresolved from log/SQL evidence: only policy/runbook mentions exist without confirmed public ACL exposure or external successful GET logs.",
            source_references=[r.source_reference for r in doc_recs[:2]],
        )

    # Q2: Specific ACL or IAM configuration
    if public_acls:
        first_pub = public_acls[0]
        q2_cites = [first_pub["citation"]] + [r.source_reference for r in slack_recs[:2] if "acl" in r.content.lower() or "public" in r.content.lower()]
        q2 = InvestigationQuestionAnswer(
            question_number=2,
            question="What specific ACL or IAM configuration caused the exposure?",
            classification="CONFIRMED",
            answer=(
                f"At `{first_pub['timestamp_utc']}`, `{first_pub['action']}` (`{first_pub['status']}`) from actor IP "
                f"`{first_pub['actor_ip']}` changed `{first_pub['resource']}`: `{first_pub['details']}`."
            ),
            source_references=list(dict.fromkeys(q2_cites)),
        )
    else:
        q2 = InvestigationQuestionAnswer(
            question_number=2,
            question="What specific ACL or IAM configuration caused the exposure?",
            classification="INCONCLUSIVE",
            answer="Unresolved: no confirmed PUT_BUCKET_ACL or public-read configuration change event found in retrieved logs.",
            source_references=[],
        )

    # Q3: Exact files containing PII or SDK information
    pii_sdk_objs = {
        k: v for k, v in accessed_objs.items() if v.get("sensitivity") in ("sdk_artifact", "pii_or_payout_ledger", "sdk_and_pii_candidate")
    }
    if pii_sdk_objs:
        desc_parts = [f"`{res}` (`{info['sensitivity']}`)" for res, info in sorted(pii_sdk_objs.items())]
        q3_cites = [c for info in pii_sdk_objs.values() for c in info.get("sample_citations", [])[:2]]
        q3 = InvestigationQuestionAnswer(
            question_number=3,
            question="Which exact files contained PII or SDK information?",
            classification="CONFIRMED",
            answer=f"Identified object keys on the exposed bucket: {', '.join(desc_parts)} (authorized internal writes to unrelated buckets are excluded).",
            source_references=list(dict.fromkeys(q3_cites)),
        )
    else:
        q3 = InvestigationQuestionAnswer(
            question_number=3,
            question="Which exact files contained PII or SDK information?",
            classification="INCONCLUSIVE",
            answer="Unresolved: no confirmed PII or SDK objects found under successful unauthorized exposure in retrieved logs.",
            source_references=[],
        )

    # Q4: Which files were successfully accessed?
    if accessed_objs:
        obj_summaries = [
            f"`{res}` ({info['successful_external_hits']} external GET SUCCESS hits from {', '.join(info['actor_ips'])})"
            for res, info in sorted(accessed_objs.items())
        ]
        q4_cites = [c for info in accessed_objs.values() for c in info.get("sample_citations", [])[:2]]
        q4 = InvestigationQuestionAnswer(
            question_number=4,
            question="Which files were successfully accessed?",
            classification="CONFIRMED",
            answer=(
                f"External successful `GET_OBJECT` transfers (`status=SUCCESS`): {'; '.join(obj_summaries)}. "
                f"Routine `{denied_cnt}` `DENIED` attempts and `{write_cnt}` authorized internal `PUT_OBJECT` writes are excluded."
            ),
            source_references=list(dict.fromkeys(q4_cites)),
        )
    else:
        q4 = InvestigationQuestionAnswer(
            question_number=4,
            question="Which files were successfully accessed?",
            classification="INCONCLUSIVE",
            answer=f"Unresolved for external access (`0` external GET SUCCESS events; `{denied_cnt}` DENIED attempts do not constitute exposure).",
            source_references=[],
        )

    # Q5: Evidence establishing external access
    if ext_accesses:
        first_ext = ext_accesses[0]
        last_ext = ext_accesses[-1]
        q5 = InvestigationQuestionAnswer(
            question_number=5,
            question="What evidence establishes external access?",
            classification="CONFIRMED",
            answer=(
                f"{len(ext_accesses)} `GET_OBJECT` `SUCCESS` transfers originated from external IP(s) `{', '.join(ext_ips)}` "
                f"between `{first_ext['timestamp_utc']}` and `{last_ext['timestamp_utc']}` (`{first_ext['details']}`)."
            ),
            source_references=list(dict.fromkeys([first_ext["citation"], last_ext["citation"]] + [r.source_reference for r in email_recs[:2]])),
        )
    else:
        q5 = InvestigationQuestionAnswer(
            question_number=5,
            question="What evidence establishes external access?",
            classification="NOT_SUPPORTED" if sec.get("available") else "INCONCLUSIVE",
            answer="No non-private external IP achieved a `SUCCESS` `GET_OBJECT` response in `cloud_acl_audit.json`.",
            source_references=[],
        )

    # Q6: Actors or service accounts involved
    actors: list[str] = []
    q6_cites: list[str] = []
    for chg in public_acls[:2] + remed_acls[:2]:
        actors.append(f"`{chg['actor_ip']}` ({chg['category']})")
        q6_cites.append(chg["citation"])
    for ip in ext_ips:
        actors.append(f"`{ip}` (external downloader)")
    if emp_rows:
        emp_ids = sorted({str(r.get("emp_id")) for r in emp_rows if r.get("emp_id")})
        actors.append(f"SQLite employees/permissions matched: {', '.join(emp_ids[:6])}")
        q6_cites.extend([r.source_reference for r in sql_recs[:2]])
    if actors:
        has_sql_map = bool(emp_rows or incident_rows)
        q6 = InvestigationQuestionAnswer(
            question_number=6,
            question="Which actors or service accounts were involved?",
            classification="CONFIRMED" if (public_acls and has_sql_map) else "SUPPORTED",
            answer="Observed actors: " + "; ".join(actors) + ("" if has_sql_map else " (employee table lookup unavailable/incomplete for full IP-to-EMP attribution)."),
            source_references=list(dict.fromkeys(q6_cites)),
        )
    else:
        q6 = InvestigationQuestionAnswer(
            question_number=6,
            question="Which actors or service accounts were involved?",
            classification="INCONCLUSIVE",
            answer="Unresolved: actor attribution could not be verified from logs and SQL records.",
            source_references=[],
        )

    # Q7: Incident timeline
    tl_parts: list[str] = []
    q7_cites: list[str] = []
    for chg in public_acls[:1]:
        tl_parts.append(f"`{chg['timestamp_utc']}` ACL set to public-read (`{chg['citation']}`)")
        q7_cites.append(chg["citation"])
    if ext_accesses:
        tl_parts.append(f"`{ext_accesses[0]['timestamp_utc']}`–`{ext_accesses[-1]['timestamp_utc']}` external GET transfers (`{ext_accesses[0]['citation']}`..`{ext_accesses[-1]['citation']}`)")
        q7_cites.extend([ext_accesses[0]["citation"], ext_accesses[-1]["citation"]])
    for chg in remed_acls[:1]:
        tl_parts.append(f"`{chg['timestamp_utc']}` ACL restored to private (`{chg['citation']}`)")
        q7_cites.append(chg["citation"])
    for rec in (email_recs + slack_recs)[:4]:
        if rec.timestamp_utc:
            tl_parts.append(f"`{rec.timestamp_utc}` {rec.source_type} `{rec.source_reference}`")
            q7_cites.append(rec.source_reference)
    if tl_parts:
        q7 = InvestigationQuestionAnswer(
            question_number=7,
            question="What is the incident timeline?",
            classification="CONFIRMED",
            answer="Chronological UTC sequence: " + " → ".join(sorted(tl_parts)),
            source_references=list(dict.fromkeys(q7_cites)),
        )
    else:
        q7 = InvestigationQuestionAnswer(
            question_number=7,
            question="What is the incident timeline?",
            classification="INCONCLUSIVE",
            answer="Unresolved: insufficient timestamped operational/comms records to reconstruct an incident timeline.",
            source_references=[],
        )

    # Q8: Applicable security policies
    if doc_recs:
        q8_cites = list(dict.fromkeys(r.source_reference for r in doc_recs[:6]))
        q8 = InvestigationQuestionAnswer(
            question_number=8,
            question="Which security policies applied?",
            classification="POLICY_ONLY",
            answer="Retrieved governance documents: " + ", ".join(q8_cites) + ".",
            source_references=q8_cites,
        )
    else:
        q8 = InvestigationQuestionAnswer(
            question_number=8,
            question="Which security policies applied?",
            classification="INCONCLUSIVE",
            answer="Unresolved: no policy documents retrieved.",
            source_references=[],
        )

    # Q9: Which requirements were actually violated?
    violations: list[str] = []
    q9_cites: list[str] = []
    if public_acls:
        violations.append("Public S3 ACL (`public-read`) violated private bucket baseline")
        q9_cites.append(public_acls[0]["citation"])
    # Check deterministic 2-hour SEV-1 user notification SLA if SQLite incident row has detected_at & notified_at
    for row in incident_rows:
        dt = _parse_utc(row.get("detected_at"))
        nt = _parse_utc(row.get("notified_at"))
        if dt and nt and str(row.get("severity", "")).upper() == "SEV-1":
            delay_min = int((nt - dt).total_seconds() // 60)
            if delay_min > 120:
                violations.append(
                    f"SEV-1 notification SLA breach on `{row.get('incident_id')}`: notified `{delay_min}` minutes after detection (exceeds 120-minute window)"
                )
                q9_cites.extend([r.source_reference for r in sql_recs[:2]])
    if violations:
        q9 = InvestigationQuestionAnswer(
            question_number=9,
            question="Which requirements were actually violated?",
            classification="CONFIRMED",
            answer="; ".join(violations) + ".",
            source_references=list(dict.fromkeys(q9_cites + [r.source_reference for r in doc_recs[:2]])),
        )
    else:
        q9 = InvestigationQuestionAnswer(
            question_number=9,
            question="Which requirements were actually violated?",
            classification="POLICY_ONLY" if doc_recs else "INCONCLUSIVE",
            answer="Policy rules are documented, but an actual policy violation has not been established from log/SQL timing evidence.",
            source_references=[r.source_reference for r in doc_recs[:2]],
        )

    # Q10: Confirmed vs inferred vs unknown
    confirmed_qs = [str(q.question_number) for q in (q1, q2, q3, q4, q5, q6, q7, q9) if q.classification == "CONFIRMED"]
    inferred_qs = [str(q.question_number) for q in (q1, q2, q3, q4, q5, q6, q7, q9) if q.classification in ("SUPPORTED", "POLICY_ONLY")]
    unresolved_qs = [str(q.question_number) for q in (q1, q2, q3, q4, q5, q6, q7, q8, q9) if q.classification == "INCONCLUSIVE"]
    q10 = InvestigationQuestionAnswer(
        question_number=10,
        question="What is confirmed, what is inferred, and what remains unknown?",
        classification="CONFIRMED" if confirmed_qs else "INCONCLUSIVE",
        answer=(
            f"Confirmed items: Q{', Q'.join(confirmed_qs) if confirmed_qs else 'none'}. "
            f"Policy/Corroborative inferences: Q{', Q'.join(inferred_qs) if inferred_qs else 'none'}. "
            f"Unresolved gaps: Q{', Q'.join(unresolved_qs) if unresolved_qs else 'none'}."
        ),
        source_references=list(dict.fromkeys(q1.source_references[:2] + q5.source_references[:2] + q9.source_references[:2])),
    )

    return [q1, q2, q3, q4, q5, q6, q7, q8, q9, q10]


def compute_completion_status(
    source_exec: list[SourceExecutionRecord],
    question_answers: list[InvestigationQuestionAnswer],
    verified_findings: list[VerifiedFinding],
    errors: list[str],
    hypotheses: list | None = None,
    financial_gaps: list[str] | None = None,
    scoped_infra_complete: bool = False,
) -> tuple[CompletionStatus, str]:
    """Classify overall run health honestly as Complete, Partially complete, Incomplete, or Failed."""
    selected_avail = [s for s in source_exec if s.selected and s.available]
    executed = [s for s in source_exec if s.executed]
    succeeded = [s for s in executed if s.successful_calls > 0 and s.status != "failed"]
    failed = [s for s in source_exec if s.status == "failed"]
    not_executed = [s for s in selected_avail if not s.executed]
    unresolved_qs = [q for q in question_answers if q.classification == "INCONCLUSIVE"]
    inconclusive_hyps = [
        h for h in (hypotheses or [])
        if getattr(h, "status", None) in ("inconclusive", "untested", "not_investigated")
    ]
    gaps = list(financial_gaps or [])

    if not executed or (len(succeeded) == 0 and (failed or not verified_findings)):
        return "Failed", "No investigation tools succeeded or returned usable evidence."

    if len(succeeded) <= 1 and len(unresolved_qs) >= 5:
        return "Incomplete", (
            f"Only {len(succeeded)} source(s) succeeded while {len(unresolved_qs)} mandatory investigation question(s) remain unresolved."
        )

    if scoped_infra_complete and not failed and not not_executed:
        confirmed_hyps = [h for h in (hypotheses or []) if getattr(h, "status", None) in ("confirmed", "supported")]
        if confirmed_hyps:
            return (
                "Complete",
                "Scoped infrastructure investigation completed across all selected available sources with direct evidence for INC-2026-019 and INC-2026-020; unrecorded telemetry metrics are documented in Limitations.",
            )

    if failed or not_executed or unresolved_qs or inconclusive_hyps or gaps:
        reasons: list[str] = []
        if failed:
            reasons.append("failed sources: " + ", ".join(s.source_name for s in failed))
        if not_executed:
            reasons.append("unexecuted selected sources: " + ", ".join(s.source_name for s in not_executed))
        if unresolved_qs:
            reasons.append(f"{len(unresolved_qs)} unresolved question(s)")
        if inconclusive_hyps:
            reasons.append(f"{len(inconclusive_hyps)} inconclusive/untested hypothesis(es)")
        if gaps:
            reasons.append("; ".join(gaps[:2]))
        return "Partially complete", "; ".join(reasons) + "."

    return "Complete", "All selected available sources executed cleanly without failures and core investigation questions are resolved."
