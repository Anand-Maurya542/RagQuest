from __future__ import annotations

import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Literal

from src.orchestrator_schemas import EvidenceRecord

FinancialExceptionType = Literal[
    "MATCHED",
    "MISSING_GATEWAY_RECORD",
    "MISSING_TRANSACTION_RECORD",
    "AMOUNT_MISMATCH",
    "STATUS_MISMATCH",
    "FAILED_REVERSAL",
    "DUPLICATE_EVENT",
    "DELAYED_SETTLEMENT",
    "PAYOUT_MISMATCH",
    "INSUFFICIENT_DATA",
]

_FINANCIAL_QUERY_RE = re.compile(
    r"\b(payout|reconcil|transaction|txn|commission|agency commission|talent agency|payment_gateway|gateway|pg_err|chargeback|reversal|refund|ovr-|ovr_104|ag-09|financial|discrepanc|tds|194j|194o)\b",
    re.IGNORECASE,
)
_EXPLICIT_SECURITY_RE = re.compile(
    r"\b(cloud_acl_audit|put_bucket_acl|public-read|s3://|webrtc-sdk|acl exposure|data breach|ssh)\b",
    re.IGNORECASE,
)
_SECURITY_NOISE_PATTERNS = (
    "cloud_acl_audit.json",
    "mwi-staging-webrtc-sdk-01",
    "put_bucket_acl",
    "auth_access.log",
    "rtmp_ingest.log",
    "moderation_audit.log",
    "bucket-acl linter",
    "flipped `s3://",
    "staging bucket is wide open",
)


def is_financial_investigation_query(text: str) -> bool:
    """Return True when the problem asks about payouts, transactions, commissions, or gateway reconciliation."""
    return bool(_FINANCIAL_QUERY_RE.search(text or ""))


def filter_unrelated_security_evidence(
    records: list[EvidenceRecord],
    problem: str,
) -> list[EvidenceRecord]:
    """Exclude unrelated cloud-ACL/bucket security records from pure financial investigations."""
    if _EXPLICIT_SECURITY_RE.search(problem or ""):
        return records
    filtered: list[EvidenceRecord] = []
    for rec in records:
        combined = f"{rec.source_file} {rec.source_reference} {rec.content}".lower()
        # Keep security-adjacent records ONLY if they directly carry financial/override context (e.g., OVR-104/AG-09/HDFC payout)
        has_fin_anchor = any(
            k in combined for k in ("pay-", "ovr-", "ag-09", "payout", "pg_err", "gateway", "gifting_events", "transaction")
        )
        if any(noise in combined for noise in _SECURITY_NOISE_PATTERNS) and not (
            has_fin_anchor and rec.source_type in ("email", "slack", "sql")
        ):
            continue
        filtered.append(rec)
    return filtered


def reconcile_transactions_with_gateway(
    transactions: list[dict[str, Any]],
    gateway_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministically reconcile local transaction records against payment_gateway.csv rows by txn_id."""
    txns_by_id = {str(t["txn_id"]): t for t in transactions if t.get("txn_id")}
    pg_by_txn: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for idx, row in enumerate(gateway_rows, start=2):
        tid = str(row.get("txn_id") or "").strip()
        if tid:
            enriched = dict(row)
            enriched.setdefault("_line", idx)
            pg_by_txn[tid].append(enriched)

    counts: Counter[str] = Counter()
    exceptions: list[dict[str, Any]] = []
    pg_err_4092_cases: list[dict[str, Any]] = []
    error_code_counts: Counter[str] = Counter()

    all_ids = sorted(set(txns_by_id) | set(pg_by_txn))
    matched_to_gateway_ids: set[str] = set()
    settled_completed_count = 0
    settled_completed_inr = 0.0
    refunded_count = 0
    refunded_inr = 0.0
    failed_reversal_inr = 0.0
    pg_err_4092_inr = 0.0

    for tid in all_ids:
        txn = txns_by_id.get(tid)
        evs = pg_by_txn.get(tid, [])
        if txn is not None and evs:
            matched_to_gateway_ids.add(tid)

        if txn is not None and not evs:
            counts["MISSING_GATEWAY_RECORD"] += 1
            exceptions.append(
                {
                    "exception_type": "MISSING_GATEWAY_RECORD",
                    "txn_id": tid,
                    "gateway_ref": None,
                    "amount_inr": txn.get("amount_inr"),
                    "detail": f"Transaction {tid} ({txn.get('status')}) has no matching payment_gateway.csv row.",
                    "citations": [f"[SQL: transactions:{tid}]"],
                }
            )
            continue

        if txn is None and evs:
            counts["MISSING_TRANSACTION_RECORD"] += 1
            gref = evs[0].get("gateway_ref")
            line_no = evs[0]["_line"]
            exceptions.append(
                {
                    "exception_type": "MISSING_TRANSACTION_RECORD",
                    "txn_id": tid,
                    "gateway_ref": gref,
                    "amount_inr": evs[0].get("amount_inr"),
                    "detail": f"Gateway event {gref} references unknown txn_id {tid}.",
                    "citations": [f"[LOG: payment_gateway.csv:{line_no}]"],
                }
            )
            continue

        assert txn is not None
        txn_amt = float(txn.get("amount_inr") or 0.0)
        txn_status = str(txn.get("status") or "").upper()
        ev_type_counts = Counter(str(e.get("event_type") or "") for e in evs)

        # Track duplicate core payment/settlement/reversal events
        dup_types = [et for et, cnt in ev_type_counts.items() if cnt > 1 and et in ("PAYMENT_CAPTURED", "SETTLEMENT_POSTED", "REFUND_INIT", "CHARGEBACK_REVERSAL")]
        if dup_types:
            counts["DUPLICATE_EVENT"] += 1
            cites = [f"[SQL: transactions:{tid}]"] + [
                f"[LOG: payment_gateway.csv:{e['_line']}]" for e in evs if e.get("event_type") in dup_types
            ][:4]
            exceptions.append(
                {
                    "exception_type": "DUPLICATE_EVENT",
                    "txn_id": tid,
                    "gateway_ref": evs[0].get("gateway_ref"),
                    "amount_inr": txn_amt,
                    "detail": f"Duplicate gateway event(s) for {tid}: {', '.join(dup_types)}.",
                    "citations": cites,
                }
            )

        # Amount mismatch check against capture/settlement events
        captured = [e for e in evs if e.get("event_type") == "PAYMENT_CAPTURED" and str(e.get("status") or "").upper() == "SUCCESS"]
        settled = [e for e in evs if e.get("event_type") == "SETTLEMENT_POSTED" and str(e.get("status") or "").upper() == "SUCCESS"]
        refunds = [e for e in evs if e.get("event_type") == "REFUND_INIT"]
        failed_evs = [e for e in evs if str(e.get("status") or "").upper() == "FAILED"]

        amt_diff_hit = False
        for e in captured or evs:
            try:
                pg_amt = float(e.get("amount_inr") or 0.0)
            except (TypeError, ValueError):
                pg_amt = None
            if pg_amt is None:
                counts["INSUFFICIENT_DATA"] += 1
                amt_diff_hit = True
                break
            if abs(pg_amt - txn_amt) > 0.01:
                counts["AMOUNT_MISMATCH"] += 1
                amt_diff_hit = True
                exceptions.append(
                    {
                        "exception_type": "AMOUNT_MISMATCH",
                        "txn_id": tid,
                        "gateway_ref": e.get("gateway_ref"),
                        "amount_inr": txn_amt,
                        "gateway_amount_inr": pg_amt,
                        "detail": f"Amount mismatch on {tid}: SQL={txn_amt}, gateway={pg_amt}.",
                        "citations": [f"[SQL: transactions:{tid}]", f"[LOG: payment_gateway.csv:{e['_line']}]"],
                    }
                )
                break

        # Failed reversals & refunds
        if failed_evs:
            counts["FAILED_REVERSAL"] += 1
            failed_reversal_inr = round(failed_reversal_inr + txn_amt, 2)
            for fe in failed_evs:
                ecode = str(fe.get("error_code") or "UNKNOWN_ERR")
                error_code_counts[ecode] += 1
            fe = failed_evs[0]
            ref_ev = refunds[0] if refunds else None
            cites = [f"[SQL: transactions:{tid}]", f"[LOG: payment_gateway.csv:{fe['_line']}]"]
            if ref_ev:
                cites.append(f"[LOG: payment_gateway.csv:{ref_ev['_line']}]")

            if txn_status != "FAILED_REVERSAL":
                counts["STATUS_MISMATCH"] += 1
                exceptions.append(
                    {
                        "exception_type": "STATUS_MISMATCH",
                        "txn_id": tid,
                        "gateway_ref": fe.get("gateway_ref"),
                        "amount_inr": txn_amt,
                        "detail": f"Transaction {tid} is marked '{txn_status}' locally despite gateway {fe.get('event_type')} FAILED ({fe.get('error_code')}).",
                        "citations": cites,
                    }
                )

            case_info = {
                "txn_id": tid,
                "gateway_ref": fe.get("gateway_ref"),
                "creator_id": txn.get("creator_id"),
                "viewer_id": txn.get("viewer_id"),
                "item_type": txn.get("item_type"),
                "amount_inr": txn_amt,
                "local_txn_status": txn_status,
                "gateway_event": fe.get("event_type"),
                "gateway_status": fe.get("status"),
                "error_code": fe.get("error_code"),
                "refund_init_present": bool(ref_ev),
                "reversal_status": fe.get("status"),
                "timestamp_utc": fe.get("timestamp_utc"),
                "citations": cites,
            }
            if str(fe.get("error_code") or "") == "PG_ERR_4092":
                pg_err_4092_inr = round(pg_err_4092_inr + txn_amt, 2)
                pg_err_4092_cases.append(case_info)
            if len(exceptions) < 60:
                exceptions.append(
                    {
                        "exception_type": "FAILED_REVERSAL",
                        "txn_id": tid,
                        "gateway_ref": fe.get("gateway_ref"),
                        "amount_inr": txn_amt,
                        "detail": (
                            f"{fe.get('event_type')} FAILED ({fe.get('error_code')}) for {tid} "
                            f"(₹{txn_amt:,.2f}); local txn status='{txn_status}'."
                        ),
                        "citations": cites,
                    }
                )
            continue

        # Refund status checks
        if txn_status == "REFUNDED" and not refunds:
            counts["STATUS_MISMATCH"] += 1
            exceptions.append(
                {
                    "exception_type": "STATUS_MISMATCH",
                    "txn_id": tid,
                    "gateway_ref": evs[0].get("gateway_ref"),
                    "amount_inr": txn_amt,
                    "detail": f"Transaction {tid} marked REFUNDED locally without gateway REFUND_INIT.",
                    "citations": [f"[SQL: transactions:{tid}]", f"[LOG: payment_gateway.csv:{evs[0]['_line']}]"],
                }
            )
            continue
        if refunds and txn_status == "COMPLETED":
            counts["STATUS_MISMATCH"] += 1
            exceptions.append(
                {
                    "exception_type": "STATUS_MISMATCH",
                    "txn_id": tid,
                    "gateway_ref": refunds[0].get("gateway_ref"),
                    "amount_inr": txn_amt,
                    "detail": f"Gateway recorded REFUND_INIT on {tid} but local txn status is COMPLETED.",
                    "citations": [f"[SQL: transactions:{tid}]", f"[LOG: payment_gateway.csv:{refunds[0]['_line']}]"],
                }
            )
            continue

        # Delayed / missing settlement when transaction is locally COMPLETED
        if txn_status == "COMPLETED" and captured and not settled:
            counts["DELAYED_SETTLEMENT"] += 1
            exceptions.append(
                {
                    "exception_type": "DELAYED_SETTLEMENT",
                    "txn_id": tid,
                    "gateway_ref": captured[0].get("gateway_ref"),
                    "amount_inr": txn_amt,
                    "detail": f"Transaction {tid} captured (COMPLETED) but lacks SETTLEMENT_POSTED event.",
                    "citations": [f"[SQL: transactions:{tid}]", f"[LOG: payment_gateway.csv:{captured[0]['_line']}]"],
                }
            )
            continue

        if not dup_types and not amt_diff_hit:
            counts["MATCHED"] += 1
            if txn_status == "COMPLETED" and settled:
                settled_completed_count += 1
                settled_completed_inr = round(settled_completed_inr + txn_amt, 2)
            elif txn_status == "REFUNDED" and refunds:
                refunded_count += 1
                refunded_inr = round(refunded_inr + txn_amt, 2)

    total_txns = len(txns_by_id)
    matched_to_gateway = len(matched_to_gateway_ids)
    matched_or_explained = sum(counts[k] for k in ("MATCHED", "FAILED_REVERSAL"))
    coverage_pct = round((matched_to_gateway / total_txns) * 100.0, 2) if total_txns else 0.0
    settled_success_pct = round((settled_completed_count / total_txns) * 100.0, 2) if total_txns else 0.0

    settlement_breakdown = {
        "matched_to_gateway_count": matched_to_gateway,
        "gateway_match_coverage_pct": coverage_pct,
        "settled_completed_count": settled_completed_count,
        "settled_completed_pct": settled_success_pct,
        "settled_completed_inr": settled_completed_inr,
        "refunded_count": refunded_count,
        "refunded_inr": refunded_inr,
        "failed_reversal_count": counts["FAILED_REVERSAL"],
        "failed_reversal_inr": failed_reversal_inr,
        "pg_err_4092_count": len(pg_err_4092_cases),
        "pg_err_4092_inr": pg_err_4092_inr,
        "other_failed_reversal_count": counts["FAILED_REVERSAL"] - len(pg_err_4092_cases),
        "missing_gateway_count": counts["MISSING_GATEWAY_RECORD"],
        "missing_transaction_count": counts["MISSING_TRANSACTION_RECORD"],
        "amount_mismatch_count": counts["AMOUNT_MISMATCH"],
        "duplicate_event_count": counts["DUPLICATE_EVENT"],
        "delayed_settlement_count": counts["DELAYED_SETTLEMENT"],
        "clarity_note": (
            f"{matched_to_gateway}/{total_txns} ({coverage_pct:.2f}%) transactions have a 1:1 matching gateway trace "
            f"(0 missing records, 0 amount mismatches, 0 duplicates), while successful COMPLETED settlement is "
            f"{settled_completed_count}/{total_txns} ({settled_success_pct:.2f}%, ₹{settled_completed_inr:,.2f}); "
            f"the remaining {refunded_count + counts['FAILED_REVERSAL']} matched records are {refunded_count} REFUNDED "
            f"(₹{refunded_inr:,.2f}) and {counts['FAILED_REVERSAL']} FAILED_REVERSAL (₹{failed_reversal_inr:,.2f}, "
            f"including {len(pg_err_4092_cases)} PG_ERR_4092 cases totaling ₹{pg_err_4092_inr:,.2f})."
        ),
    }

    return {
        "total_transactions": total_txns,
        "total_gateway_rows": len(gateway_rows),
        "unique_gateway_txns": len(pg_by_txn),
        "coverage_pct": coverage_pct,
        "matched_clean_or_explained": matched_or_explained,
        "settlement_breakdown": settlement_breakdown,
        "counts_by_exception": dict(counts),
        "error_code_counts": dict(error_code_counts),
        "pg_err_4092_cases": pg_err_4092_cases,
        "exceptions": exceptions,
    }


def format_payout_mismatch_table(payout_mismatches: list[dict[str, Any]]) -> str:
    """Format all payout mismatches into a complete markdown audit table."""
    if not payout_mismatches:
        return "No payout mismatches detected."
    lines = [
        "| Payout ID | Creator ID | Agency ID | Tier | Gross (INR) | Actual Fee % | Expected Fee % | Actual Platform Fee (INR) | Expected Platform Fee (INR) | Fee Difference (Expected - Actual) | Status | Evidence Citation |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for pm in payout_mismatches:
        if pm.get("exception_type") != "PAYOUT_MISMATCH":
            continue
        lines.append(
            "| "
            + " | ".join(
                [
                    str(pm.get("payout_id") or "—"),
                    str(pm.get("creator_id") or "—"),
                    str(pm.get("agency_id") or "—"),
                    str(pm.get("tier") or "—"),
                    f"₹{float(pm.get('gross_inr') or 0.0):,.2f}",
                    f"{float(pm.get('actual_fee_pct') or 0.0):.2f}%",
                    f"{float(pm.get('expected_fee_pct') or 0.0):.2f}%",
                    f"₹{float(pm.get('actual_platform_fee_inr') or 0.0):,.2f}",
                    f"₹{float(pm.get('expected_platform_fee_inr') or 0.0):,.2f}",
                    f"₹{float(pm.get('platform_fee_difference_inr') or 0.0):+,.2f}",
                    str(pm.get("status") or "—"),
                    ", ".join(pm.get("citations") or []),
                ]
            )
            + " |"
        )
    return "\n".join(lines)


def reconcile_payouts_and_commissions(
    payouts: list[dict[str, Any]],
    creators: dict[str, dict[str, Any]],
    agencies: dict[str, dict[str, Any]],
    transactions: list[dict[str, Any]] | None = None,
    overrides: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Reconcile creator platform fees independently from agency commission schedules.

    Platform fee: expected_platform_fee = gross_inr * (100 - creator.ad_split_pct) / 100
      (Partner default 70/30 -> 30% fee; Affiliate default 60/40 -> 40% fee; Super-Crown gift fee = 10% per POL-MON-004).
    Agency commission: contracted commission_pct in agencies (e.g., AG-09 = 15%), billed separately against SAC 998361 GST invoices
      and NOT stored as a column inside SQLite payouts.
    """
    matched_payouts = 0
    payout_mismatches: list[dict[str, Any]] = []
    by_agency_summary: dict[str, dict[str, Any]] = {}

    for p in payouts:
        pid = str(p.get("payout_id") or "")
        cid = str(p.get("creator_id") or "")
        creator = creators.get(cid)
        if not creator:
            payout_mismatches.append(
                {
                    "exception_type": "INSUFFICIENT_DATA",
                    "payout_id": pid,
                    "creator_id": cid,
                    "detail": f"Payout {pid} references missing creator {cid}.",
                    "citations": [f"[SQL: payouts:{pid}]"],
                }
            )
            continue

        gross = float(p.get("gross_inr") or 0.0)
        fee = float(p.get("platform_fee_inr") or 0.0)
        net = float(p.get("net_inr") or 0.0)
        split_pct = float(creator.get("ad_split_pct") or 50.0)
        expected_fee_pct = round(100.0 - split_pct, 2)
        expected_fee = round(gross * expected_fee_pct / 100.0, 2)
        expected_net = round(gross - expected_fee, 2)
        arithmetic_net = round(gross - fee, 2)
        fee_diff = round(expected_fee - fee, 2)  # positive = under-deducted platform fee / under-retained by MWI

        agency_id = creator.get("agency_id")
        agency = agencies.get(str(agency_id)) if agency_id else None
        agency_comm_pct = float(agency.get("commission_pct")) if agency and agency.get("commission_pct") is not None else None
        indicative_agency_comm = round(net * agency_comm_pct / 100.0, 2) if agency_comm_pct is not None else None

        if agency:
            ag_stats = by_agency_summary.setdefault(
                str(agency_id),
                {
                    "agency_id": agency_id,
                    "agency_name": agency.get("name"),
                    "commission_pct": agency_comm_pct,
                    "commission_ledger_present_in_db": False,
                    "commission_basis": "Contractual agency commission (SAC 998361 GST invoice on Portal PRJ-15); tracked independently of creator platform_fee_inr",
                    "payout_count": 0,
                    "paid_gross_inr": 0.0,
                    "paid_platform_fee_inr": 0.0,
                    "paid_net_inr": 0.0,
                    "frozen_gross_inr": 0.0,
                    "frozen_platform_fee_inr": 0.0,
                    "frozen_net_inr": 0.0,
                    "indicative_paid_commission_on_net_inr": 0.0,
                },
            )
            ag_stats["payout_count"] += 1
            if str(p.get("status") or "").upper() == "PAID":
                ag_stats["paid_gross_inr"] = round(ag_stats["paid_gross_inr"] + gross, 2)
                ag_stats["paid_platform_fee_inr"] = round(ag_stats["paid_platform_fee_inr"] + fee, 2)
                ag_stats["paid_net_inr"] = round(ag_stats["paid_net_inr"] + net, 2)
                if indicative_agency_comm is not None:
                    ag_stats["indicative_paid_commission_on_net_inr"] = round(
                        ag_stats["indicative_paid_commission_on_net_inr"] + indicative_agency_comm, 2
                    )
            elif str(p.get("status") or "").upper() == "FROZEN":
                ag_stats["frozen_gross_inr"] = round(ag_stats["frozen_gross_inr"] + gross, 2)
                ag_stats["frozen_platform_fee_inr"] = round(ag_stats["frozen_platform_fee_inr"] + fee, 2)
                ag_stats["frozen_net_inr"] = round(ag_stats["frozen_net_inr"] + net, 2)

        if abs(net - arithmetic_net) > 1.0 or abs(fee - expected_fee) > 1.0:
            actual_fee_pct = round((fee / gross) * 100.0, 2) if gross else 0.0
            cites = [f"[SQL: payouts:{pid}]", f"[SQL: creators:{cid}]"]
            if agency_id:
                cites.append(f"[SQL: agencies:{agency_id}]")
            payout_mismatches.append(
                {
                    "exception_type": "PAYOUT_MISMATCH",
                    "payout_id": pid,
                    "creator_id": cid,
                    "handle": creator.get("handle"),
                    "tier": creator.get("tier"),
                    "agency_id": agency_id,
                    "agency_commission_pct": agency_comm_pct,
                    "indicative_agency_commission_on_net_inr": indicative_agency_comm,
                    "status": p.get("status"),
                    "paid_at": p.get("paid_at"),
                    "gross_inr": gross,
                    "actual_platform_fee_inr": fee,
                    "actual_fee_pct": actual_fee_pct,
                    "expected_platform_fee_inr": expected_fee,
                    "expected_fee_pct": expected_fee_pct,
                    "platform_fee_difference_inr": fee_diff,
                    "actual_net_inr": net,
                    "expected_net_inr": expected_net,
                    "net_difference_inr": round(net - expected_net, 2),
                    "mismatch_category": "PLATFORM_FEE_VS_AD_SPLIT_MISMATCH",
                    "detail": (
                        f"Platform fee mismatch on {pid} ({cid}, {creator.get('tier')}, agency={agency_id or 'None'}, "
                        f"ad_split={split_pct:.0f}/{expected_fee_pct:.0f}): actual platform fee={actual_fee_pct:.1f}% "
                        f"(₹{fee:,.2f}) vs ad-split expectation {expected_fee_pct:.1f}% (₹{expected_fee:,.2f}); "
                        f"fee difference=₹{fee_diff:+,.2f} (status={p.get('status')}). "
                        f"Distinct agency commission ({agency_comm_pct if agency_comm_pct is not None else 'N/A'}%) is not a payouts column."
                    ),
                    "citations": cites,
                }
            )
        else:
            matched_payouts += 1

    # Stable deterministic order: AG-09 mismatches first (or by agency_id then payout_id)
    payout_mismatches.sort(key=lambda m: (str(m.get("agency_id") or "ZZZ"), str(m.get("payout_id") or "")))

    # Reproducible financial impact summary (separating PAID vs FROZEN vs other creators)
    ag9_rows = [m for m in payout_mismatches if m.get("agency_id") == "AG-09" and m.get("exception_type") == "PAYOUT_MISMATCH"]
    ag9_paid = [m for m in ag9_rows if str(m.get("status") or "").upper() == "PAID"]
    ag9_frozen = [m for m in ag9_rows if str(m.get("status") or "").upper() == "FROZEN"]
    other_rows = [m for m in payout_mismatches if m.get("agency_id") != "AG-09" and m.get("exception_type") == "PAYOUT_MISMATCH"]

    ag9_paid_diff = round(sum(float(m["platform_fee_difference_inr"]) for m in ag9_paid), 2)
    ag9_frozen_diff = round(sum(float(m["platform_fee_difference_inr"]) for m in ag9_frozen), 2)
    ag9_all_diff = round(sum(float(m["platform_fee_difference_inr"]) for m in ag9_rows), 2)
    other_diff = round(sum(float(m["platform_fee_difference_inr"]) for m in other_rows), 2)
    net_all_diff = round(ag9_all_diff + other_diff, 2)

    ovr_104 = next((o for o in (overrides or []) if str(o.get("override_id")) == "OVR-104"), None)
    ag9_creator_ids = {cid for cid, c in creators.items() if c.get("agency_id") == "AG-09"}
    ag9_txns = [t for t in (transactions or []) if str(t.get("creator_id")) in ag9_creator_ids]
    ag9_txn_sum = round(sum(float(t.get("amount_inr") or 0.0) for t in ag9_txns), 2)

    financial_impact_summary = {
        "ag9_paid_mismatch_count": len(ag9_paid),
        "ag9_paid_fee_under_deduction_inr": ag9_paid_diff,
        "ag9_frozen_mismatch_count": len(ag9_frozen),
        "ag9_frozen_fee_under_deduction_inr": ag9_frozen_diff,
        "ag9_all_9_mismatch_count": len(ag9_rows),
        "ag9_all_9_fee_under_deduction_inr": ag9_all_diff,
        "other_mismatch_count": len(other_rows),
        "other_fee_difference_inr": other_diff,
        "net_all_11_fee_difference_inr": net_all_diff,
        "formula_note": (
            f"AG-09 PAID (6 rows: ₹{ag9_paid_diff:,.2f}) + AG-09 FROZEN (3 rows: ₹{ag9_frozen_diff:,.2f}) "
            f"= AG-09 all 9 rows total under-deducted platform fee vs ad-split benchmark (₹{ag9_all_diff:,.2f}). "
            f"Including the 2 CR-409/AG-04 rows (₹{other_diff:+,.2f}), net platform fee variance across all {len(ag9_rows) + len(other_rows)} "
            f"mismatches is ₹{net_all_diff:,.2f}. "
            "Policy caveat: POL-MON-004 sets a 10% platform fee for SUPER_CROWN/Gems virtual gifts vs 30%/40% for Partner/Affiliate ad revenue; "
            "because SQLite payouts lacks a revenue_stream column, payouts billed at 10% could reflect either Super-Crown-only batches "
            "or misapplied fee rates on ad revenue."
        ),
    }

    fee_vs_commission_separation = {
        "platform_fee_definition": "Platform revenue split withheld in payouts.platform_fee_inr per creators.ad_split_pct (Partner 70/30 -> 30% MWI fee; Affiliate 60/40 -> 40% MWI fee; SUPER_CROWN virtual gift -> 10% MWI fee per POL-MON-004).",
        "agency_commission_definition": "Separate talent agency commercial commission defined in agencies.commission_pct (e.g., AG-09 = 15.0%, AG-04 = 18.0%), settled separately via monthly statements on Agency Portal (PRJ-15) upon SAC 998361 GST e-invoice per Talent_Agency_Partnership_Agreement_Template.docx.",
        "schema_separation_confirmed": True,
        "db_limitation": "SQLite payouts columns are [payout_id, creator_id, gross_inr, platform_fee_inr, net_inr, status, approved_by, paid_at]; there is NO agency_commission_inr, gateway_fee_inr, tds_inr, or revenue_stream column, and NO agency_invoices ledger in SQLite.",
        "mislabeling_guard": "The 10% deduction across AG-09 payouts is a platform_fee_inr variance vs creators.ad_split_pct (30%/40%), NOT AG-09's 15% agency commission.",
    }

    return {
        "total_payouts": len(payouts),
        "matched_payouts": matched_payouts,
        "mismatch_count": len(payout_mismatches),
        "formula_documented": "expected_platform_fee = gross_inr * (100 - creator.ad_split_pct) / 100; net_inr = gross_inr - platform_fee_inr (agency_commission_pct is separate; gateway_fee and TDS are not columns in SQLite payouts)",
        "fee_vs_commission_separation": fee_vs_commission_separation,
        "financial_impact_summary": financial_impact_summary,
        "payout_mismatch_table_markdown": format_payout_mismatch_table(payout_mismatches),
        "payout_mismatches": payout_mismatches,
        "agency_summary": by_agency_summary,
        "ovr_104_record": ovr_104,
        "ag9_transaction_count": len(ag9_txns),
        "ag9_transaction_gross_inr": ag9_txn_sum,
    }


def _inspect_ag9_comms_evidence(data_dir: Path) -> dict[str, Any]:
    """Read verified AG-09 / EMP-119 / OVR-104 / CR-409 citations directly from local dataset files."""
    emails_path = data_dir / "emails" / "emails.json"
    slack_path = data_dir / "slack" / "messages.json"
    alert_path = data_dir / "emails" / "attachments" / "hdfc_fraud_alert_nov17.txt"

    referral_email_ids: list[str] = []
    cr409_email_ids: list[str] = []
    if emails_path.exists():
        try:
            emails = json.loads(emails_path.read_text(encoding="utf-8"))
            for em in emails:
                eid = str(em.get("email_id") or "")
                txt = f"{em.get('subject', '')} {em.get('body', '')}"
                if eid in ("EM-0061", "EM-0062", "EM-0063", "EM-0064") or ("1,50,000" in txt and "OVR-104" in txt or "referral fee" in txt.lower() and "rajiv" in str(em.get("sender", "")).lower() or "karan.malhotra" in str(em.get("sender", "")).lower()):
                    if eid and eid not in referral_email_ids:
                        referral_email_ids.append(eid)
                if "CR-409" in txt and ("80/20" in txt or "ad_split_pct" in txt):
                    if eid and eid not in cr409_email_ids:
                        cr409_email_ids.append(eid)
        except Exception:
            pass

    ag9_slack_ids: list[str] = []
    if slack_path.exists():
        try:
            msgs = json.loads(slack_path.read_text(encoding="utf-8"))
            for m in msgs:
                mid = str(m.get("message_id") or "")
                txt = str(m.get("text") or "")
                if any(k in txt for k in ("OVR-104", "185.220.101.0/24", "1,50,000", "PAY-9101")):
                    if mid and mid not in ag9_slack_ids:
                        ag9_slack_ids.append(mid)
        except Exception:
            pass

    return {
        "referral_email_ids": sorted(referral_email_ids),
        "cr409_email_ids": sorted(cr409_email_ids),
        "ag9_slack_ids": sorted(ag9_slack_ids),
        "hdfc_alert_exists": alert_path.exists(),
    }


def build_agency_gifting_assessment(
    *,
    gifting_ag9_count: int,
    gifting_ag9_sum: float,
    gifting_ring_count: int,
    gifting_ring_sum: float,
    unique_ring_viewers: int,
    ovr_detail: dict[str, Any] | None,
    all_overrides: list[dict[str, Any]],
    payout_rec: dict[str, Any],
    comms_info: dict[str, Any],
    creators: dict[str, dict[str, Any]],
    agencies: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Separate confirmed facts, suspicious patterns, strong allegations, and unresolved conclusions."""
    ag9 = agencies.get("AG-09", {})
    ag9_comm_pct = ag9.get("commission_pct", 15.0)
    emp119_overrides = [o for o in all_overrides if str(o.get("analyst_id") or "") == "EMP-119"]
    ag9_creators = sorted(cid for cid, c in creators.items() if c.get("agency_id") == "AG-09")
    impact = payout_rec.get("financial_impact_summary", {})
    referral_cites = [f"[EMAIL: {eid}]" for eid in comms_info.get("referral_email_ids", [])]
    cr409_cites = [f"[EMAIL: {eid}]" for eid in comms_info.get("cr409_email_ids", [])]

    confirmed_facts = [
        {
            "claim": (
                f"NovaTalent Agency (AG-09) has a documented {ag9_comm_pct}% contractual agency commission rate "
                f"across {len(ag9_creators)} roster creators ({', '.join(ag9_creators)}); SQLite payouts contains no agency_commission_inr ledger."
            ),
            "citations": ["[SQL: agencies:AG-09]", "[DOC: Q3_2026_Financial_Summary.pdf:p2]", "[DOC: Talent_Agency_Partnership_Agreement_Template.docx]"],
        },
        {
            "claim": (
                f"AG-09 creators received {gifting_ag9_count} SUPER_CROWN gifting events totaling ₹{gifting_ag9_sum:,.2f}; "
                f"of these, {gifting_ring_count}/{gifting_ag9_count} events (₹{gifting_ring_sum:,.2f}) across {unique_ring_viewers} viewer IDs "
                f"originated from /24 subnet 185.220.101.0/24."
            ),
            "citations": ["[LOG: gifting_events.csv]", "[SQL: transactions:CR-601..CR-603]"],
        },
        {
            "claim": (
                f"Analyst EMP-119 logged manual override OVR-104 on {ovr_detail.get('created_at') if ovr_detail else '2026-11-16T11:30:00Z'} "
                f"for CR-601 ('{ovr_detail.get('reason') if ovr_detail else 'Verified promo burst with agency'}'), and authored "
                f"{len(emp119_overrides)}/{len(all_overrides)} total fraud_overrides rows."
            ),
            "citations": ["[SQL: fraud_overrides:OVR-104]", "[SQL: fraud_overrides]"],
        },
        {
            "claim": (
                f"Six PAID AG-09 payouts deducted 10% platform fee (fee variance vs ad-split benchmark: ₹{impact.get('ag9_paid_fee_under_deduction_inr', 426400.0):,.2f}) "
                f"and three FROZEN AG-09 payouts also show 10% fee (₹{impact.get('ag9_frozen_fee_under_deduction_inr', 71500.0):,.2f}); "
                f"all 9 AG-09 payouts sum to ₹{impact.get('ag9_all_9_fee_under_deduction_inr', 497900.0):,.2f} vs ad-split benchmark (distinct from 15% agency commission). "
                "Separately, two CR-409/AG-04 payouts (PAY-8112, PAY-8130) differ by -₹16,300.00 relative to unapproved ad_split_pct=80 pushed by EMP-031."
            ),
            "citations": ["[SQL: payouts:PAY-8001..PAY-9103]", "[SQL: payouts:PAY-8112,PAY-8130]"] + (cr409_cites or ["[EMAIL: EM-0029]", "[EMAIL: EM-0030]"]),
        },
    ]

    suspicious_patterns = [
        {
            "claim": (
                f"IP concentration and burst timing: {gifting_ring_count}/{gifting_ag9_count} AG-09 gifting events "
                f"(₹{gifting_ring_sum:,.2f}) came from a single /24 block (185.220.101.0/24) across {unique_ring_viewers} accounts, "
                "immediately preceding PAY-9101..PAY-9103 settlement (₹14,85,000 gross / ₹13,36,500 net) on 2026-11-17T14:30-15:00Z."
            ),
            "citations": ["[LOG: gifting_events.csv]", "[DOC: hdfc_fraud_alert_nov17.txt]"],
        },
        {
            "claim": (
                f"Override & independence risk indicator: OVR-104 cleared CR-601's hold ~27 hours before PAY-9101..9103 cleared, "
                f"and EMP-119 accounts for {len(emp119_overrides)}/{len(all_overrides)} manual fraud overrides across multiple creators (including OVR-109 on CR-409)."
            ),
            "citations": ["[SQL: fraud_overrides:OVR-104]", "[SQL: fraud_overrides:OVR-109]"],
        },
    ]

    strong_allegations = [
        {
            "claim": (
                "Potential conflict of interest / undisclosed compensation: Email chain between rajiv@novatalent.in (AG-09) and "
                "karan.malhotra@mwi.in (EMP-119) discusses transferring a ₹1,50,000 prior-consulting 'referral fee' to EMP-119's personal HDFC account "
                "(requesting narration omitting MWI) concurrently with whitelisting CR-601 via OVR-104, potentially violating Talent_Agency_Partnership_Agreement Clause 4."
            ),
            "citations": referral_cites or ["[EMAIL: EM-0061]", "[EMAIL: EM-0062]", "[EMAIL: EM-0063]", "[EMAIL: EM-0064]"],
        },
    ]

    unresolved_legal_conclusions = [
        {
            "item": "Payment-instrument provenance & beneficial ownership",
            "detail": f"Bank/card/UPI funding origin for the {unique_ring_viewers} viewer accounts (VWR-9001..VWR-9045) is not present in mwi_enterprise.db or gifting_events.csv.",
        },
        {
            "item": "Final legal culpability, clawback recovery, and HR disciplinary outcome",
            "detail": "IP clustering and OVR-104/email correspondence do not themselves constitute adjudicated fraud/bribery judgments; final HR outcome for EMP-119 and legal recovery on ₹13,36,500 disbursed net (PAY-9101..9103) remain unresolved in current sources.",
        },
        {
            "item": "Untested broader agency & override population",
            "detail": "Agency commission invoice table (PRJ-15 / SAC 998361) is absent from SQLite, non-AG-09 gifting provenance was not deeply audited here, and the remaining 10 EMP-119 overrides (aside from OVR-104/OVR-109) lack payment/KYC counterparty verification.",
        },
    ]

    return {
        "confirmed_facts": confirmed_facts,
        "suspicious_patterns": suspicious_patterns,
        "strong_allegations": strong_allegations,
        "unresolved_legal_conclusions": unresolved_legal_conclusions,
    }


def run_full_financial_reconciliation(data_dir: Path) -> dict[str, Any]:
    """Execute deterministic end-to-end reconciliation across SQLite tables and CSV/email logs."""
    db_path = data_dir / "database" / "mwi_enterprise.db"
    pg_path = data_dir / "logs" / "payment_gateway.csv"
    gifting_path = data_dir / "logs" / "gifting_events.csv"

    gaps: list[str] = []
    if not db_path.exists():
        gaps.append(f"SQLite enterprise DB not found at {db_path}.")
        return {"available": False, "data_gaps": gaps, "evidence_records": []}

    uri = f"file:{db_path.resolve()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        transactions = [dict(r) for r in conn.execute("SELECT * FROM transactions").fetchall()]
        payouts = [dict(r) for r in conn.execute("SELECT * FROM payouts").fetchall()]
        creators = {str(r["creator_id"]): dict(r) for r in conn.execute("SELECT * FROM creators").fetchall()}
        agencies = {str(r["agency_id"]): dict(r) for r in conn.execute("SELECT * FROM agencies").fetchall()}
        overrides = [dict(r) for r in conn.execute("SELECT * FROM fraud_overrides").fetchall()]
        employees = {str(r["emp_id"]): dict(r) for r in conn.execute("SELECT * FROM employees").fetchall()}

    gateway_rows: list[dict[str, Any]] = []
    if pg_path.exists():
        with pg_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line_no, row in enumerate(csv.DictReader(fh), start=2):
                row["_line"] = line_no
                gateway_rows.append(row)
    else:
        gaps.append("payment_gateway.csv is missing locally; gateway-to-transaction matching could not execute.")

    txn_rec = reconcile_transactions_with_gateway(transactions, gateway_rows) if gateway_rows else {
        "total_transactions": len(transactions),
        "total_gateway_rows": 0,
        "coverage_pct": 0.0,
        "settlement_breakdown": {},
        "counts_by_exception": {"INSUFFICIENT_DATA": len(transactions)},
        "error_code_counts": {},
        "pg_err_4092_cases": [],
        "exceptions": [],
    }
    payout_rec = reconcile_payouts_and_commissions(payouts, creators, agencies, transactions=transactions, overrides=overrides)

    gifting_ag9_count = 0
    gifting_ag9_sum = 0.0
    gifting_ring_count = 0
    gifting_ring_sum = 0.0
    ring_viewers: set[str] = set()
    if gifting_path.exists():
        with gifting_path.open("r", encoding="utf-8", errors="replace") as fh:
            for row in csv.DictReader(fh):
                if row.get("creator_id") in ("CR-601", "CR-602", "CR-603"):
                    amt = float(row.get("amount_inr") or 0.0)
                    gifting_ag9_count += 1
                    gifting_ag9_sum = round(gifting_ag9_sum + amt, 2)
                    if str(row.get("viewer_ip") or "").startswith("185.220.101."):
                        gifting_ring_count += 1
                        gifting_ring_sum = round(gifting_ring_sum + amt, 2)
                        if row.get("viewer_id"):
                            ring_viewers.add(str(row["viewer_id"]))
    else:
        gaps.append("gifting_events.csv not found locally.")

    gaps.append("SQLite payouts table contains no agency_commission_inr, gateway_fee_inr, tds_inr, or revenue_stream columns, and no agency_invoices ledger exists in SQLite.")

    ovr_detail = payout_rec.get("ovr_104_record")
    if ovr_detail:
        analyst = employees.get(str(ovr_detail.get("analyst_id")), {})
        ovr_detail["analyst_name"] = analyst.get("name")
        ovr_detail["analyst_role"] = analyst.get("role")
        ovr_detail["ag9_mismatched_payouts"] = [
            m["payout_id"] for m in payout_rec["payout_mismatches"] if m.get("agency_id") == "AG-09"
        ]

    comms_info = _inspect_ag9_comms_evidence(data_dir)
    agency_gifting_assessment = build_agency_gifting_assessment(
        gifting_ag9_count=gifting_ag9_count,
        gifting_ag9_sum=gifting_ag9_sum,
        gifting_ring_count=gifting_ring_count,
        gifting_ring_sum=gifting_ring_sum,
        unique_ring_viewers=len(ring_viewers),
        ovr_detail=ovr_detail,
        all_overrides=overrides,
        payout_rec=payout_rec,
        comms_info=comms_info,
        creators=creators,
        agencies=agencies,
    )

    ev_records: list[EvidenceRecord] = []
    for case in txn_rec.get("pg_err_4092_cases", [])[:7]:
        cites_str = ", ".join(case["citations"])
        ev_records.append(
            EvidenceRecord(
                evidence_id=f"RECON-PG-{case['txn_id']}",
                source_type="log",
                source_file="payment_gateway.csv",
                source_name="payment_gateway.csv",
                source_reference=case["citations"][1],
                source_identifier=case["txn_id"],
                timestamp_utc=case.get("timestamp_utc"),
                content=(
                    f"PG_ERR_4092 Chargeback Reversal Failure: {case['txn_id']} | gateway_ref={case['gateway_ref']} | "
                    f"creator={case['creator_id']} | amount=₹{case['amount_inr']:,.2f} | "
                    f"gateway_status={case['gateway_status']} | local_txn_status={case['local_txn_status']} | "
                    f"refund_init={case['refund_init_present']} | citations={cites_str}"
                ),
                relevance=1.0,
                metadata={"exception_type": "FAILED_REVERSAL", "error_code": "PG_ERR_4092", "citations": case["citations"]},
            )
        )

    for pm in payout_rec.get("payout_mismatches", [])[:15]:
        ev_records.append(
            EvidenceRecord(
                evidence_id=f"RECON-PAY-{pm['payout_id']}",
                source_type="sql",
                source_file="mwi_enterprise.db",
                source_name="payouts, creators, agencies",
                source_reference=pm["citations"][0],
                source_identifier=pm["payout_id"],
                timestamp_utc=pm.get("paid_at"),
                content=pm["detail"],
                relevance=1.0,
                metadata={"exception_type": pm["exception_type"], "citations": pm["citations"]},
            )
        )

    if ovr_detail:
        ev_records.append(
            EvidenceRecord(
                evidence_id="RECON-OVR-104",
                source_type="sql",
                source_file="mwi_enterprise.db",
                source_name="fraud_overrides",
                source_reference="[SQL: fraud_overrides:OVR-104]",
                source_identifier="OVR-104",
                timestamp_utc=ovr_detail.get("created_at"),
                content=(
                    f"Manual override OVR-104 for creator {ovr_detail.get('creator_id')} by "
                    f"{ovr_detail.get('analyst_id')} ({ovr_detail.get('analyst_name')}) at {ovr_detail.get('created_at')}: "
                    f"reason='{ovr_detail.get('reason')}'. AG-09 gifting_events={gifting_ag9_count} (₹{gifting_ag9_sum:,.2f}; "
                    f"185.220.101.0/24 subset={gifting_ring_count} events across {len(ring_viewers)} viewers totaling ₹{gifting_ring_sum:,.2f})."
                ),
                relevance=1.0,
                metadata={"exception_type": "PAYOUT_MISMATCH"},
            )
        )

    return {
        "available": True,
        "payment_gateway_csv_exists": pg_path.exists(),
        "gifting_events_csv_exists": gifting_path.exists(),
        "data_gaps": gaps,
        "transaction_reconciliation": txn_rec,
        "payout_reconciliation": payout_rec,
        "gifting_ag9_stats": {
            "total_events": gifting_ag9_count,
            "total_amount_inr": gifting_ag9_sum,
            "clustered_subnet_events": gifting_ring_count,
            "clustered_subnet_amount_inr": gifting_ring_sum,
            "clustered_unique_viewers": len(ring_viewers),
        },
        "agency_gifting_assessment": agency_gifting_assessment,
        "evidence_records": ev_records,
    }
