"""Limpeza de texto e geração de chaves de deduplicação e conteúdo."""

import hashlib
import html
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

from app.domain.exceptions import ParserError
from app.domain.schemas import OfferIn, RawOffer
from app.processing.categories import category_from_paths
from app.processing.prices import calculate_discount_pct, parse_price

_BLOCK_TAG = re.compile(r"(?i)<\s*(br|/p|/li|/h[1-6]|/div)\s*/?>")
_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def clean_html(text: str | None) -> str | None:
    """Remove tags HTML, decodifica entidades e colapsa espaços em branco."""
    if not text:
        return None

    without_blocks = _BLOCK_TAG.sub(" ", text)
    without_tags = _TAG.sub(" ", without_blocks)
    unescaped = html.unescape(without_tags)
    cleaned = _WHITESPACE.sub(" ", unescaped).strip()
    return cleaned or None


def _normalize_key_part(value: str | None) -> str:
    if not value:
        return ""

    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = decomposed.encode("ascii", "ignore").decode("ascii").lower()
    return _NON_ALNUM.sub("-", ascii_text).strip("-")


def make_dedup_key(name: str, brand: str | None = None, unit: str | None = None) -> str:
    """Gera SHA-1 estável de ``nome|marca|unidade`` normalizados."""
    payload = "|".join(
        (
            _normalize_key_part(name),
            _normalize_key_part(brand),
            _normalize_key_part(unit),
        )
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _decimal_hash_part(value: Decimal | None) -> str:
    return "" if value is None else format(value.quantize(Decimal("0.01")), "f")


def _datetime_hash_part(value: datetime | None) -> str:
    return "" if value is None else value.isoformat()


def make_content_hash(
    current_price: Decimal,
    previous_price: Decimal | None = None,
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
    campaign_tags: list[str] | None = None,
) -> str:
    """Gera SHA-256 do conteúdo relevante da oferta.

    Mudanças de preço, validade ou campanhas produzem um hash diferente, o que
    dispara a gravação de um novo registro em ``price_history``.
    """
    tags = ",".join(sorted(campaign_tags or []))
    payload = "|".join(
        (
            _decimal_hash_part(current_price),
            _decimal_hash_part(previous_price),
            _datetime_hash_part(valid_from),
            _datetime_hash_part(valid_until),
            tags,
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_offer(raw: RawOffer) -> OfferIn:
    """Converte um ``RawOffer`` do coletor em ``OfferIn`` validado."""
    name = clean_html(raw.name)
    if not name:
        raise ParserError("Oferta sem nome de produto")

    current_price = parse_price(raw.raw_current_price)
    if current_price is None or current_price <= 0:
        raise ParserError(f"Preço atual inválido para {name!r}: {raw.raw_current_price!r}")

    previous_price = parse_price(raw.raw_previous_price)
    if previous_price is not None and previous_price <= current_price:
        previous_price = None

    category_name, category_slug = category_from_paths(raw.category_path)
    unit = (raw.unit or "un").strip() or "un"
    description = clean_html(raw.description)

    return OfferIn(
        supermarket_slug=raw.supermarket_slug,
        store_region_key=raw.store_region_key,
        external_id=raw.external_id,
        sku_id=raw.sku_id,
        ean=raw.ean,
        name=name,
        description=description,
        brand=clean_html(raw.brand),
        unit=unit,
        image_url=raw.image_url,
        category_name=category_name,
        category_slug=category_slug,
        dedup_key=make_dedup_key(name, raw.brand, unit),
        current_price=current_price,
        previous_price=previous_price,
        discount_pct=calculate_discount_pct(current_price, previous_price),
        valid_from=raw.valid_from,
        valid_until=raw.valid_until,
        campaign_tags=list(raw.campaign_tags),
        source_url=raw.source_url,
        content_hash=make_content_hash(
            current_price,
            previous_price,
            raw.valid_from,
            raw.valid_until,
            raw.campaign_tags,
        ),
    )
