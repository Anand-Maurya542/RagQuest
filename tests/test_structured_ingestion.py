from __future__ import annotations

import io
import sqlite3

import pandas as pd
import pytest

from src.structured_ingestion import (
    _dedupe_columns,
    parse_structured_file,
    sanitize_identifier,
)


def test_sanitize_and_dedupe_identifiers() -> None:
    assert sanitize_identifier("Q3 Creator Payouts (Final)!") == "q3_creator_payouts_final"
    assert sanitize_identifier("2026_sales") == "tbl_2026_sales"
    assert sanitize_identifier("_table_manifest") == "table_manifest"
    assert _dedupe_columns(["Amount ($)", "Amount ($)", "1st Month"]) == [
        "amount",
        "amount_2",
        "col_3_1st_month",
    ]


def test_parse_csv_and_validation() -> None:
    csv_bytes = (
        "creator_id,creator_name,payout_usd,onboarding_passed\n"
        "C001,Asha Verma,12500.50,true\n"
        "C002,Rohan Das,42000.00,false\n"
    ).encode("utf-8")

    tables, warnings, sha = parse_structured_file("folder/creator_payouts.csv", csv_bytes)
    assert warnings == []
    assert len(sha) == 64
    assert len(tables) == 1
    table_name, df = tables[0]
    assert table_name == "creator_payouts"
    assert list(df.columns) == ["creator_id", "creator_name", "payout_usd", "onboarding_passed"]
    assert len(df) == 2

    with pytest.raises(ValueError, match="Unsupported structured file type"):
        parse_structured_file("notes.pdf", b"%PDF-1.4")

    with pytest.raises(ValueError, match="not valid UTF-8"):
        parse_structured_file("bad.csv", b"\xff\xfe\x00\x80")


def test_parse_multi_sheet_xlsx_skips_empty_sheets() -> None:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        pd.DataFrame({"region": ["North", "South"], "revenue": [100, 250]}).to_excel(
            writer, sheet_name="Summary", index=False
        )
        pd.DataFrame().to_excel(writer, sheet_name="EmptySheet", index=False)

    tables, warnings, _ = parse_structured_file("q3_metrics.xlsx", buf.getvalue())
    assert len(tables) == 1
    assert tables[0][0] == "q3_metrics_summary"
    assert len(tables[0][1]) == 2
    assert len(warnings) == 1
    assert "skipped empty worksheet" in warnings[0]


def test_parse_sqlite_database_extracts_tables(tmp_path) -> None:
    db_path = tmp_path / "sample.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE creators (creator_id TEXT, kyc_status TEXT)")
        conn.execute("INSERT INTO creators VALUES ('C1', 'FAILED')")
        conn.execute("CREATE TABLE payouts (payout_id TEXT, net_inr REAL)")
        conn.execute("INSERT INTO payouts VALUES ('P1', 50000.0)")
        conn.commit()

    tables, warnings, _ = parse_structured_file("sample.db", db_path.read_bytes())
    assert warnings == []
    assert [name for name, _ in tables] == ["creators", "payouts"]
    assert list(tables[0][1].columns) == ["creator_id", "kyc_status"]
    assert tables[1][1].iloc[0]["net_inr"] == 50000.0
