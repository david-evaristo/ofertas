"""Safe price conversion and discount percentage calculation."""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_CENT = Decimal("0.01")
_NON_PRICE_CHARS = re.compile(r"[^\d,.\-]")
_CURRENCY_PREFIX = re.compile(r"(?i)r\$")


def _normalize_separators(text: str) -> str:
    """Convert pt-BR/en-US separators to a format accepted by Decimal."""
    has_comma = "," in text
    has_dot = "." in text

    if has_comma and has_dot:
        if text.rfind(",") > text.rfind("."):
            # pt-BR: 1.234,56
            return text.replace(".", "").replace(",", ".")
        # en-US: 1,234.56
        return text.replace(",", "")

    if has_comma:
        return text.replace(",", ".")

    if has_dot:
        parts = text.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) <= 3):
            # 1.234 and 1.234.567 are treated as thousands separators
            return "".join(parts)

    return text


def parse_price(value: str | int | float | Decimal | None) -> Decimal | None:
    """Convert a raw monetary value into a two-decimal `Decimal`.

    Accepts `"R$ 12,90"`, `"1.234,56"`, `"12.90"`, `float`, `int`, and `Decimal`.
    Returns `None` for missing, empty, invalid, or negative inputs.
    """
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, (int, float)):
        try:
            parsed = Decimal(str(value))
        except InvalidOperation:
            return None
    elif isinstance(value, str):
        text = value.replace("\xa0", " ").strip()
        if not text:
            return None

        text = _CURRENCY_PREFIX.sub("", text)
        text = _NON_PRICE_CHARS.sub("", text)
        if not text or not any(ch.isdigit() for ch in text):
            return None

        text = _normalize_separators(text)
        try:
            parsed = Decimal(text)
        except InvalidOperation:
            return None
    else:
        return None

    if not parsed.is_finite() or parsed < 0:
        return None

    try:
        return parsed.quantize(_CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def calculate_discount_pct(
    current_price: Decimal | None, previous_price: Decimal | None
) -> Decimal | None:
    """Calculate the discount percentage only when the price actually decreased."""
    if current_price is None or previous_price is None:
        return None
    if current_price <= 0 or previous_price <= current_price:
        return None

    discount = (previous_price - current_price) / previous_price * 100
    return discount.quantize(_CENT, rounding=ROUND_HALF_UP)
