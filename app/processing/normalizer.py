"""Text cleanup and generation of deduplication and content hashes."""

import hashlib
import html
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

from app.domain.exceptions import ParserError
from app.domain.schemas import OfferIn, RawOffer
from app.processing.categories import category_from_paths
from app.processing.measures import extract_measure
from app.processing.prices import calculate_discount_pct, parse_price

_BLOCK_TAG = re.compile(r"(?i)<\s*(br|/p|/li|/h[1-6]|/div)\s*/?>")
_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_NON_DIGIT = re.compile(r"\D+")
_VALID_GTIN_LENGTHS = frozenset({8, 12, 13, 14})


def clean_html(text: str | None) -> str | None:
    """Remove HTML tags, decode entities, and collapse whitespace."""
    if not text:
        return None

    without_blocks = _BLOCK_TAG.sub(" ", text)
    without_tags = _TAG.sub(" ", without_blocks)
    unescaped = html.unescape(without_tags)
    cleaned = _WHITESPACE.sub(" ", unescaped).strip()
    return cleaned or None


def _normalize_key_part(value: str | None) -> str:
    """Normalize a text part into a lowercase ASCII slug."""
    if not value:
        return ""

    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = decomposed.encode("ascii", "ignore").decode("ascii").lower()
    return _NON_ALNUM.sub("-", ascii_text).strip("-")


def normalize_ean(value: str | None) -> str | None:
    """Validate and normalize a GTIN/EAN barcode, returning None when invalid.

    Accepts GTIN-8, UPC-12, EAN-13, and GTIN-14 codes with valid check digits,
    rejects all-zero placeholders, in-store variable-weight EAN-13 prefixes
    starting with ``2``, and restricted/internal GTIN-8 prefixes (``00``, ``02``,
    ``2``), and pads UPC-12 codes to 13 digits.
    """
    if not value:
        return None

    digits = _NON_DIGIT.sub("", value)
    if len(digits) not in _VALID_GTIN_LENGTHS or set(digits) == {"0"}:
        return None
    if len(digits) == 13 and digits.startswith("2"):
        return None
    if len(digits) == 8 and digits.startswith(("00", "02", "2")):
        return None

    total = sum(
        int(ch) * (3 if index % 2 == 0 else 1)
        for index, ch in enumerate(reversed(digits[:-1]))
    )
    expected_check = (10 - (total % 10)) % 10
    if int(digits[-1]) != expected_check:
        return None

    if len(digits) == 12:
        return f"0{digits}"
    return digits


def make_dedup_key(name: str, brand: str | None = None, unit: str | None = None) -> str:
    """Generate a stable SHA-1 hash of normalized name, brand, and unit."""
    payload = "|".join(
        (
            _normalize_key_part(name),
            _normalize_key_part(brand),
            _normalize_key_part(unit),
        )
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _decimal_hash_part(value: Decimal | None) -> str:
    """Format a price as a two-decimal string for hashing."""
    return "" if value is None else format(value.quantize(Decimal("0.01")), "f")


def _datetime_hash_part(value: datetime | None) -> str:
    """Format a timestamp as an ISO string for hashing."""
    return "" if value is None else value.isoformat()


def make_content_hash(
    current_price: Decimal,
    previous_price: Decimal | None = None,
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
    campaign_tags: list[str] | None = None,
    *,
    club_price: Decimal | None = None,
    club_type: str | None = None,
    requires_membership: bool = False,
    limit_per_customer: str | None = None,
    channel: str = "online",
    campaign_key: str | None = None,
) -> str:
    """Generate a SHA-256 hash of the offer's relevant content.

    Price, validity, club terms, or campaign changes produce a different hash,
    which triggers a new record in `price_history`.
    """
    tags = ",".join(sorted(campaign_tags or []))
    parts = [
        _decimal_hash_part(current_price),
        _decimal_hash_part(previous_price),
        _datetime_hash_part(valid_from),
        _datetime_hash_part(valid_until),
        tags,
    ]
    if any(
        (
            club_price is not None,
            club_type is not None,
            requires_membership,
            limit_per_customer is not None,
            channel != "online",
            campaign_key is not None,
        )
    ):
        parts.extend(
            (
                _decimal_hash_part(club_price),
                club_type or "",
                "1" if requires_membership else "0",
                limit_per_customer or "",
                channel,
                campaign_key or "",
            )
        )
    payload = "|".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _merge_review_reason(existing: str | None, addition: str) -> str:
    """Combine deterministic review reasons without duplicates."""
    if not existing:
        return addition
    parts = [part.strip() for part in existing.split(";") if part.strip()]
    if addition not in parts:
        parts.append(addition)
    return "; ".join(parts)


def normalize_offer(raw: RawOffer) -> OfferIn:
    """Convert a collector `RawOffer` into a validated `OfferIn`."""
    name = clean_html(raw.name)
    if not name:
        raise ParserError("Offer has no product name")

    current_price = parse_price(raw.raw_current_price)
    if current_price is None or current_price <= 0:
        raise ParserError(f"Invalid current price for {name!r}: {raw.raw_current_price!r}")

    previous_price = parse_price(raw.raw_previous_price)
    if previous_price is not None and previous_price <= current_price:
        previous_price = None

    needs_review = raw.needs_review
    review_reason = raw.review_reason
    club_price = parse_price(raw.raw_club_price)
    if club_price is not None and (club_price <= 0 or club_price >= current_price):
        club_price = None
        needs_review = True
        review_reason = _merge_review_reason(review_reason, "invalid club price")

    category_name, category_slug = category_from_paths(raw.category_path)
    unit = (raw.unit or "un").strip() or "un"
    measure = extract_measure(name, unit)
    description = clean_html(raw.description)
    limit_per_customer = clean_html(raw.limit_per_customer)
    combo_unit_price = parse_price(raw.raw_combo_unit_price)
    if combo_unit_price is not None and combo_unit_price <= 0:
        combo_unit_price = None

    return OfferIn(
        supermarket_slug=raw.supermarket_slug,
        store_region_key=raw.store_region_key,
        store_region_keys=list(raw.store_region_keys),
        channel=raw.channel,
        campaign_key=raw.campaign_key,
        store_scope=raw.store_scope,
        external_id=raw.external_id,
        sku_id=raw.sku_id,
        ean=normalize_ean(raw.ean),
        name=name,
        description=description,
        brand=clean_html(raw.brand),
        unit=unit,
        base_unit=measure.base_unit if measure is not None else None,
        base_quantity=measure.base_quantity if measure is not None else None,
        image_url=raw.image_url,
        category_name=category_name,
        category_slug=category_slug,
        dedup_key=make_dedup_key(name, raw.brand, unit),
        current_price=current_price,
        previous_price=previous_price,
        club_price=club_price,
        club_type=raw.club_type,
        requires_membership=raw.requires_membership,
        min_quantity=max(1, raw.min_quantity),
        combo_unit_price=combo_unit_price,
        limit_per_customer=limit_per_customer,
        discount_pct=calculate_discount_pct(current_price, previous_price),
        valid_from=raw.valid_from,
        valid_until=raw.valid_until,
        campaign_tags=list(raw.campaign_tags),
        confidence=raw.confidence,
        needs_review=needs_review,
        review_reason=review_reason,
        source_url=raw.source_url,
        content_hash=make_content_hash(
            current_price,
            previous_price,
            raw.valid_from,
            raw.valid_until,
            raw.campaign_tags,
            club_price=club_price,
            club_type=raw.club_type,
            requires_membership=raw.requires_membership,
            limit_per_customer=limit_per_customer,
            channel=raw.channel,
            campaign_key=raw.campaign_key,
        ),
    )
