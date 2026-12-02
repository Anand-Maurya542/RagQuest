from __future__ import annotations

import pytest

from src.calculator import safe_calculate


def test_safe_calculate_basic_and_aggregations() -> None:
    assert safe_calculate("600000 - 420000") == 180000
    assert safe_calculate("round((420000 / 600000) * 100, 2)") == 70.0
    assert safe_calculate("sum([100, 200, 300]) / len([100, 200, 300])") == 200.0
    assert safe_calculate("max(12, 48, 30)") == 48


@pytest.mark.parametrize(
    "bad_expr",
    [
        "",
        "__import__('os').system('ls')",
        "open('/etc/passwd').read()",
        "2 ** 5000",
        "[x for x in range(10)]",
    ],
)
def test_safe_calculate_rejects_unsafe_expressions(bad_expr: str) -> None:
    with pytest.raises(ValueError):
        safe_calculate(bad_expr)
