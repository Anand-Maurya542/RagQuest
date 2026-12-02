from __future__ import annotations

import pytest

from src.sql_executor import validate_read_only_sql


ALLOWED = {"creator_payouts", "creators"}


def test_allows_valid_select_and_cte_queries() -> None:
    sql1 = "SELECT creator_name, SUM(payout_usd) FROM creator_payouts GROUP BY creator_name;"
    assert validate_read_only_sql(sql1, ALLOWED) == (
        "SELECT creator_name, SUM(payout_usd) FROM creator_payouts GROUP BY creator_name"
    )

    sql2 = """
    ```sql
    WITH failed AS (
        SELECT creator_id, creator_name FROM creators WHERE onboarding_status = 'FAILED'
    )
    SELECT f.creator_name, p.payout_usd, p.approved_by
    FROM failed f
    JOIN biz.creator_payouts p ON f.creator_id = p.creator_id
    ORDER BY p.payout_usd DESC
    ```
    """
    validated = validate_read_only_sql(sql2, ALLOWED, schema_name="biz")
    assert validated.startswith("WITH failed AS")


@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "-- just a comment",
        "DELETE FROM creator_payouts",
        "DROP TABLE creator_payouts",
        "UPDATE creator_payouts SET payout_usd = 0",
        "INSERT INTO creator_payouts VALUES (1, 'x')",
        "SELECT * FROM creator_payouts; DROP TABLE creators",
        "WITH d AS (DELETE FROM creator_payouts RETURNING *) SELECT * FROM d",
        "SELECT * INTO new_tbl FROM creator_payouts",
        "SELECT * FROM public.document_chunks",
        "SELECT * FROM pg_catalog.pg_roles",
        "SELECT pg_read_file('/etc/passwd') FROM creator_payouts",
        "SELECT * FROM unknown_table",
    ],
)
def test_rejects_unsafe_or_disallowed_sql(bad_sql: str) -> None:
    with pytest.raises(ValueError):
        validate_read_only_sql(bad_sql, ALLOWED, schema_name="biz")
