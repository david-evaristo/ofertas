"""Deterministic parsing of product measures and unit price calculation."""

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

BaseUnit = Literal["kg", "l", "un"]

_MULTIPACK_MEASURE_RE = re.compile(
    r"(?<![0-9.,])(\d+)\s*[xX]\s*(\d+(?:[.,]\d+)?)\s*(kg|gg?|mg|ml|lt|l|litros?)\b",
    re.IGNORECASE,
)
_MEASURE_RE = re.compile(
    r"(?<![0-9.,])(\d+(?:[.,]\d+)?)\s*(kg|gg?|mg|ml|lt|l|litros?)\b",
    re.IGNORECASE,
)
_LEVE_PAGUE_RE = re.compile(
    r"\bleve\s+(\d+)\s+pague\s+(\d+)\b",
    re.IGNORECASE,
)
_COUNT_PREFIX_RE = re.compile(
    r"(?:\bc\s*/\s*|\bcom\s+|\bpack\s+)(\d+)\s*(?:un(?:id(?:ades?)?)?|rolos?|capsulas?|folhas?)?\b",
    re.IGNORECASE,
)
_COUNT_SUFFIX_RE = re.compile(
    r"\b(\d+)\s*(?:un(?:id(?:ades?)?)?|rolos?|capsulas?)\b",
    re.IGNORECASE,
)
_LINEAR_CM_RE = re.compile(
    r"(?<![0-9.,])(\d+(?:[.,]\d+)?)\s*cm\b",
    re.IGNORECASE,
)
_BAZAR_UTENSIL_RE = re.compile(
    r"\b(?:taca|tacas|taça|taças|copo|copos|pote|potes|tigela|tigelas|"
    r"jarra|jarras|prato|pratos|jogo|conjunto|forma|formas|assadeira|assadeiras|"
    r"panela|panelas|frigideira|frigideiras|xicara|xicaras|xícara|xícaras|"
    r"caneca|canecas|balde|baldes|travessa|travessas)\b",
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
    if unit in {"g", "gg"}:
        return MeasureInfo("kg", (amount / Decimal("1000")).normalize())
    if unit == "mg":
        return MeasureInfo("kg", (amount / Decimal("1000000")).normalize())
    if unit in {"l", "lt", "litro", "litros"}:
        return MeasureInfo("l", amount.normalize())
    if unit == "ml":
        return MeasureInfo("l", (amount / Decimal("1000")).normalize())
    return None


def extract_linear_dimensions_cm(text: str) -> tuple[Decimal, ...]:
    """Extract sorted unique linear dimensions in centimeters from product text."""
    if not text:
        return ()
    dims: set[Decimal] = set()
    for match in _LINEAR_CM_RE.finditer(text):
        value = _to_decimal(match.group(1))
        if value is not None:
            dims.add(value.normalize())
    return tuple(sorted(dims))


def extract_measure(name: str, unit: str | None = None) -> MeasureInfo | None:
    """Extract normalized `(base_unit, base_quantity)` from product name and unit."""
    combined = f"{name} {unit or ''}".strip()
    if not combined:
        return None

    is_bazar = _BAZAR_UTENSIL_RE.search(combined) is not None

    multi_match = _MULTIPACK_MEASURE_RE.search(combined)
    if multi_match is not None:
        count = _to_decimal(multi_match.group(1))
        per_item = _to_decimal(multi_match.group(2))
        if count is not None and per_item is not None:
            qty = per_item if is_bazar else count * per_item
            converted = _convert_unit(qty, multi_match.group(3))
            if converted is not None:
                return converted

    leve_match = _LEVE_PAGUE_RE.search(combined)
    measure_match = _MEASURE_RE.search(combined)
    count_match = _COUNT_PREFIX_RE.search(combined) or _COUNT_SUFFIX_RE.search(combined)

    if leve_match is not None:
        take_qty = _to_decimal(leve_match.group(1))
        if take_qty is not None:
            if measure_match is not None and not is_bazar:
                per_item = _to_decimal(measure_match.group(1))
                if per_item is not None:
                    converted = _convert_unit(per_item * take_qty, measure_match.group(2))
                    if converted is not None:
                        return converted
            return MeasureInfo("un", take_qty.normalize())

    if measure_match is not None:
        amount = _to_decimal(measure_match.group(1))
        if amount is not None:
            if count_match is not None:
                count = _to_decimal(count_match.group(1))
                if count is not None and count > 1:
                    if is_bazar:
                        return MeasureInfo("un", count.normalize())
                    converted = _convert_unit(amount * count, measure_match.group(2))
                    if converted is not None:
                        return converted
            converted = _convert_unit(amount, measure_match.group(2))
            if converted is not None:
                return converted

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
