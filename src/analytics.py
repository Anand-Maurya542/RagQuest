from __future__ import annotations

import math
import statistics

from src.evidence_analysis import analyze_evidence, build_evidence_records
from src.investigation_schemas import DeterministicAnalyticsResult
from src.orchestrator_schemas import DocumentSearchOutput, SqlQueryOutput

_PERIOD_HINTS = ("quarter", "month", "week", "period", "year", "date", "paid_at", "created_at")
_SEGMENT_HINTS = (
    "tier",
    "status",
    "department",
    "region",
    "segment",
    "category",
    "channel",
    "severity",
    "kyc_status",
    "product",
    "item_type",
)


def compute_percentage_change(previous: float, current: float) -> float | None:
    """Compute exact percentage change from previous to current."""
    if previous == 0:
        return None
    return round(((current - previous) / abs(previous)) * 100.0, 2)


def identify_trend(values: list[float]) -> str:
    """Classify a numeric sequence as increasing, decreasing, flat, or mixed via slope."""
    if len(values) < 2:
        return "insufficient_points"
    if all(v == values[0] for v in values):
        return "flat"

    n = len(values)
    mean_x = (n - 1) / 2.0
    mean_y = sum(values) / n
    denom = sum((i - mean_x) ** 2 for i in range(n))
    if denom == 0:
        return "flat"
    slope = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(values)) / denom

    non_decreasing = all(values[i] <= values[i + 1] for i in range(n - 1))
    non_increasing = all(values[i] >= values[i + 1] for i in range(n - 1))
    if non_decreasing and slope > 0:
        return "increasing"
    if non_increasing and slope < 0:
        return "decreasing"
    rel_scale = abs(mean_y) if abs(mean_y) > 1e-9 else 1.0
    if abs(slope) / rel_scale < 0.01:
        return "flat"
    return "increasing_with_fluctuations" if slope > 0 else "decreasing_with_fluctuations"


def compute_period_over_period(
    rows: list[dict],
    period_col: str,
    metric_col: str,
) -> dict | None:
    """Compute sorted period-over-period deltas, percentage changes, and trend."""
    points: list[tuple[str, float]] = []
    for row in rows:
        p_val = row.get(period_col)
        m_val = row.get(metric_col)
        if p_val is None or m_val is None or isinstance(m_val, bool):
            continue
        if isinstance(m_val, (int, float)):
            points.append((str(p_val), float(m_val)))
    if len(points) < 2:
        return None

    points.sort(key=lambda item: item[0])
    transitions: list[dict] = []
    for idx in range(1, len(points)):
        prev_p, prev_v = points[idx - 1]
        curr_p, curr_v = points[idx]
        transitions.append(
            {
                "from_period": prev_p,
                "to_period": curr_p,
                "previous_value": round(prev_v, 4),
                "current_value": round(curr_v, 4),
                "delta": round(curr_v - prev_v, 4),
                "pct_change": compute_percentage_change(prev_v, curr_v),
            }
        )

    values = [v for _, v in points]
    overall_pct = compute_percentage_change(values[0], values[-1])
    return {
        "period_column": period_col,
        "metric_column": metric_col,
        "periods": [p for p, _ in points],
        "trend": identify_trend(values),
        "overall_delta": round(values[-1] - values[0], 4),
        "overall_pct_change": overall_pct,
        "transitions": transitions,
    }


def compare_segments(
    rows: list[dict],
    segment_col: str,
    metric_col: str,
) -> list[dict]:
    """Compute deterministic per-segment count, sum, average, and share percentage."""
    grouped: dict[str, list[float]] = {}
    for row in rows:
        seg = row.get(segment_col)
        val = row.get(metric_col)
        if seg is None or val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            grouped.setdefault(str(seg), []).append(float(val))
    if len(grouped) < 2:
        return []

    grand_total = sum(sum(vals) for vals in grouped.values())
    results: list[dict] = []
    for seg, vals in sorted(grouped.items(), key=lambda item: -sum(item[1])):
        seg_sum = sum(vals)
        results.append(
            {
                "segment_column": segment_col,
                "segment_value": seg,
                "metric_column": metric_col,
                "count": len(vals),
                "sum": round(seg_sum, 4),
                "avg": round(seg_sum / len(vals), 4),
                "share_pct": round((seg_sum / grand_total) * 100.0, 2) if grand_total != 0 else None,
            }
        )
    return results


def compute_pearson_correlation(xs: list[float], ys: list[float]) -> float | None:
    """Compute Pearson correlation coefficient r in pure Python (requires >= 3 points)."""
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mean_x) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - mean_y) ** 2 for y in ys))
    if den_x == 0 or den_y == 0:
        return None
    return round(num / (den_x * den_y), 4)


def run_deterministic_analytics(
    document_results: list[DocumentSearchOutput],
    sql_results: list[SqlQueryOutput],
) -> DeterministicAnalyticsResult:
    """Run deterministic Python analytics across collected SQL and document tool results."""
    period_comparisons: list[dict] = []
    percentage_changes: list[dict] = []
    trends: list[dict] = []
    segment_comparisons: list[dict] = []
    aggregate_metrics: list[dict] = []
    correlations: list[dict] = []
    missing_flags: list[str] = []
    contradictions: list[str] = []
    non_comparable_scopes: list[dict] = []
    seen_nc: set[tuple[str, str, str]] = set()

    for doc_res in document_results:
        if doc_res.status == "empty":
            missing_flags.append(f"Document search '{doc_res.query}' returned 0 chunks.")
        elif doc_res.status == "error":
            missing_flags.append(f"Document search '{doc_res.query}' failed: {doc_res.error}")

    for sql_res in sql_results:
        if sql_res.status in ("no_rows", "empty_schema", "cannot_answer"):
            missing_flags.append(f"SQL step '{sql_res.question}' returned status={sql_res.status}.")
            continue
        if sql_res.status == "error":
            missing_flags.append(f"SQL step '{sql_res.question}' failed: {sql_res.error}")
            continue
        if not sql_res.rows:
            continue

        rows = sql_res.rows
        cols = sql_res.columns or list(rows[0].keys())
        numeric_cols = [
            col for col in cols
            if any(
                isinstance(r.get(col), (int, float)) and not isinstance(r.get(col), bool)
                for r in rows
            )
        ]

        # Null checks inside returned SQL rows
        for col in cols:
            null_count = sum(1 for r in rows if r.get(col) is None)
            if null_count > 0:
                missing_flags.append(
                    f"SQL result for '{sql_res.question}' has {null_count}/{len(rows)} NULL values in '{col}'."
                )

        # Aggregate metrics per numeric column
        for col in numeric_cols:
            vals = [
                float(r[col]) for r in rows
                if isinstance(r.get(col), (int, float)) and not isinstance(r.get(col), bool)
            ]
            if not vals:
                continue
            aggregate_metrics.append(
                {
                    "question": sql_res.question,
                    "column": col,
                    "count": len(vals),
                    "sum": round(sum(vals), 4),
                    "min": round(min(vals), 4),
                    "max": round(max(vals), 4),
                    "mean": round(statistics.mean(vals), 4),
                    "median": round(statistics.median(vals), 4),
                }
            )

        # Period-over-period & trend analysis
        period_cols = [c for c in cols if any(h in c.lower() for h in _PERIOD_HINTS)]
        for p_col in period_cols[:1]:
            for m_col in numeric_cols[:2]:
                pop = compute_period_over_period(rows, p_col, m_col)
                if pop:
                    period_comparisons.append(pop)
                    trends.append(
                        {
                            "period_column": p_col,
                            "metric_column": m_col,
                            "trend": pop["trend"],
                            "overall_pct_change": pop["overall_pct_change"],
                        }
                    )
                    for tr in pop["transitions"]:
                        if tr["pct_change"] is not None:
                            percentage_changes.append(
                                {
                                    "metric": m_col,
                                    "from": tr["from_period"],
                                    "to": tr["to_period"],
                                    "delta": tr["delta"],
                                    "pct_change": tr["pct_change"],
                                }
                            )

        # Segment comparison
        seg_cols = [
            c for c in cols
            if c not in numeric_cols and (any(h in c.lower() for h in _SEGMENT_HINTS) or len(cols) <= 4)
        ]
        for s_col in seg_cols[:1]:
            for m_col in numeric_cols[:2]:
                segs = compare_segments(rows, s_col, m_col)
                if segs:
                    segment_comparisons.extend(segs[:10])

        # Pairwise Pearson correlation (explicitly distinguishing correlation from causation)
        if len(rows) >= 3 and len(numeric_cols) >= 2:
            for i in range(len(numeric_cols)):
                for j in range(i + 1, min(len(numeric_cols), i + 3)):
                    c1, c2 = numeric_cols[i], numeric_cols[j]
                    pairs = [
                        (float(r[c1]), float(r[c2]))
                        for r in rows
                        if isinstance(r.get(c1), (int, float))
                        and not isinstance(r.get(c1), bool)
                        and isinstance(r.get(c2), (int, float))
                        and not isinstance(r.get(c2), bool)
                    ]
                    r_val = compute_pearson_correlation([p[0] for p in pairs], [p[1] for p in pairs])
                    if r_val is not None:
                        correlations.append(
                            {
                                "column_x": c1,
                                "column_y": c2,
                                "sample_size": len(pairs),
                                "pearson_r": r_val,
                                "note": "Statistical correlation only; does not establish causation.",
                            }
                        )

    # Cross-source numeric contradictions & NON_COMPARABLE_SCOPE pairs via Milestone 3 analyzer
    for doc_res in document_results:
        for sql_res in sql_results:
            recs = build_evidence_records(doc_res, sql_res)
            ea = analyze_evidence(recs, doc_res, sql_res)
            for conflict in ea.conflicts:
                if conflict not in contradictions:
                    contradictions.append(conflict)
            for nc in getattr(ea, "non_comparable_comparisons", []):
                sig = (str(nc.get("sql_column")), str(nc.get("document_source")), str(nc.get("document_raw")))
                if sig not in seen_nc and len(non_comparable_scopes) < 10:
                    seen_nc.add(sig)
                    non_comparable_scopes.append(nc)

    return DeterministicAnalyticsResult(
        period_comparisons=period_comparisons,
        percentage_changes=percentage_changes,
        trends=trends,
        segment_comparisons=segment_comparisons,
        aggregate_metrics=aggregate_metrics,
        correlations=correlations,
        missing_data_flags=missing_flags,
        contradictions=contradictions,
        non_comparable_scopes=non_comparable_scopes,
    )
