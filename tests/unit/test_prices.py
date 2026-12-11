"""Unit tests for price parsing and discount calculation."""

from decimal import Decimal

import pytest

from app.processing.prices import calculate_discount_pct, parse_price


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("R$ 12,90", Decimal("12.90")),
        ("R$ 1.234,56", Decimal("1234.56")),
        ("1.234,56", Decimal("1234.56")),
        ("12.90", Decimal("12.90")),
        ("1.234", Decimal("1234.00")),
        ("12", Decimal("12.00")),
        ("  R$\u00a08,79  ", Decimal("8.79")),
        (8.79, Decimal("8.79")),
        (10, Decimal("10.00")),
        (Decimal("3.5"), Decimal("3.50")),
        (Decimal("0"), Decimal("0.00")),
    ],
)
def test_parse_price_accepts_common_formats(value: object, expected: Decimal) -> None:
    """Parse the common currency, separator, and numeric input formats."""
    assert parse_price(value) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", "abc", "R$", "R$ ,", "-5", "-R$ 10,00", True, False, float("nan")],
)
def test_parse_price_rejects_invalid_values(value: object) -> None:
    """Return None for missing, empty, malformed, negative, and boolean inputs."""
    assert parse_price(value) is None  # type: ignore[arg-type]


def test_calculate_discount_pct() -> None:
    """Calculate the percentage when the current price is lower than the previous one."""
    assert calculate_discount_pct(Decimal("80.00"), Decimal("100.00")) == Decimal("20.00")
    assert calculate_discount_pct(Decimal("8.79"), Decimal("9.49")) == Decimal("7.38")


def test_calculate_discount_pct_without_discount() -> None:
    """Return None when there is no real price reduction or data is missing."""
    assert calculate_discount_pct(Decimal("10"), Decimal("10")) is None
    assert calculate_discount_pct(Decimal("12"), Decimal("10")) is None
    assert calculate_discount_pct(Decimal("10"), None) is None
    assert calculate_discount_pct(None, Decimal("10")) is None
    assert calculate_discount_pct(Decimal("0"), Decimal("10")) is None
