"""Deterministic parsing of product measures and unit price calculation."""

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

BaseUnit = Literal["kg", "l", "un"]

_MULTIPACK_MEASURE_RE = re.compile(
    r"\b(\d+)\s*[xX]\s*(\d+(?:[.,]\d+)?)\s*(kg|g|mg|ml|lt|l|litros?)\b",
    re.IGNORECASE,
)
_MEASURE_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(kg|g|mg|ml|lt|l|litros?)\b",
    re.IGNORECASE,
)
_COUNT_PREFIX_RE = re.compile(
    r"(?:\bc\s*/\s*|\bcom\s+)(\d+)\s*(?:un(?:id(?:ades?)?)?|rolos?|capsulas?|folhas?)?\b",
    re.IGNORECASE,
)
_COUNT_SUFFIX_RE = re.compile(
    r"\b(\d+)\s*(?:un(?:id(?:ades?)?)?|rolos?|capsulas?)\b",
    re.IGNORECASE,
)
_BARE_KG_RE = re.compile(r"\bkg\b", re.IGNORECASE)
_BARE_LITER_RE = re.compile(r"\b(?:lt|litros?|l)\b", re.IGNORECASE)
_BARE_UNIT_RE = re.compile(r"\b(?:un|unid|unidade)\b", re.IGNORECASE)


@dataclass(frozen=True)
class MeasureInfo:
    """Normalized base unit and quantity for unit price comparison."""

    base_unit: BaseUnit
    base_quantity: Decimal


def _to_decimal(raw: str | float | int | Decimal) -> Decimal | None:
    """Parse a numeric string or number into a positive Decimal."""
    try:
        value = Decimal(str(raw).replace(",", ".").strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def _convert_unit(amount: Decimal, raw_unit: str) -> MeasureInfo | None:
    """Convert an amount and raw unit token into canonical `kg` or `l`."""
    unit = raw_unit.lower()
    if unit == "kg":
        return MeasureInfo("kg", amount.normalize())
    if unit == "g":
        return MeasureInfo("kg", (amount / Decimal("1000")).normalize())
    if unit == "mg":
        return MeasureInfo("kg", (amount / Decimal("1000000")).normalize())
    if unit in {"l", "lt", "litro", "litros"}:
        return MeasureInfo("l", amount.normalize())
    if unit == "ml":
        return MeasureInfo("l", (amount / Decimal("1000")).normalize())
    return None


def extract_measure(name: str, unit: str | None = None) -> MeasureInfo | None:
    """Extract normalized `(base_unit, base_quantity)` from product name and unit."""
    combined = f"{name} {unit or ''}".strip()
    if not combined:
        return None

    multi_match = _MULTIPACK_MEASURE_RE.search(combined)
    if multi_match is not None:
        count = _to_decimal(multi_match.group(1))
        per_item = _to_decimal(multi_match.group(2))
        if count is not None and per_item is not None:
            converted = _convert_unit(count * per_item, multi_match.group(3))
            if converted is not None:
                return converted

    measure_match = _MEASURE_RE.search(combined)
    if measure_match is not None:
        amount = _to_decimal(measure_match.group(1))
        if amount is not None:
            converted = _convert_unit(amount, measure_match.group(2))
            if converted is not None:
                return converted

    count_match = _COUNT_PREFIX_RE.search(combined) or _COUNT_SUFFIX_RE.search(combined)
    if count_match is not None:
        count = _to_decimal(count_match.group(1))
        if count is not None:
            return MeasureInfo("un", count.normalize())

    if _BARE_KG_RE.search(combined):
        return MeasureInfo("kg", Decimal("1"))
    if unit and _BARE_LITER_RE.search(unit):
        return MeasureInfo("l", Decimal("1"))
    if unit and _BARE_UNIT_RE.search(unit):
        return MeasureInfo("un", Decimal("1"))

    return None


def normalize_measure_pair(
    base_unit: str | None,
    base_quantity: float | int | Decimal | None,
) -> MeasureInfo | None:
    """Validate an explicit `(base_unit, base_quantity)` pair."""
    if base_unit not in {"kg", "l", "un"} or base_quantity is None:
        return None
    qty = _to_decimal(base_quantity)
    if qty is None:
        return None
    return MeasureInfo(base_unit=base_unit, base_quantity=qty.normalize())  # type: ignore[arg-type]


def compute_unit_price(
    effective_price: Decimal,
    base_quantity: Decimal | float | None,
) -> Decimal | None:
    """Compute price per base unit (`kg`, `l`, or `un`) rounded to 2 decimal places."""
    if base_quantity is None or effective_price <= 0:
        return None
    qty = base_quantity if isinstance(base_quantity, Decimal) else _to_decimal(base_quantity)
    if qty is None or qty <= 0:
        return None
    return (effective_price / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
