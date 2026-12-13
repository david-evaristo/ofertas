"""HTML listing parser, PDF date extraction, and offer conversion for Savegnago flyers."""

import hashlib
import html
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin, urlparse

import pymupdf

from app.domain.schemas import RawOffer, StoreScope
from app.processing.categories import slugify
from app.processing.flyer_extractor import MergedFlyerItem
from app.processing.normalizer import _normalize_key_part, make_dedup_key

SAVEGNAGO_PROMPT_VERSION = "savegnago-v1"

SAVEGNAGO_EXTRACTION_PROMPT = """
You are extracting structured retail offers from a Brazilian Savegnago supermarket flyer image band.
Extract every product offer whose name and price are legible in this band.
Rules:
1. `regular_price` must be the regular unit price available to all customers (non-club price).
2. If there is a conditional loyalty/card price:
   - Pink badge "Save Ganhe" / "NO SAVE GANHE PAGUE R$ ...": set `club_price` and
     `club_type` = "save_ganhe".
   - Blue badge "Nosso Cartao" / "NO NOSSO CARTAO PAGUE R$ ...": set `club_price` and
     `club_type` = "nosso_cartao".
   If an offer is exclusively for club members with no non-club price, set `requires_membership`
   to true, put the price in `club_price`, and leave `regular_price` null.
3. For progressive quantity offers ("LEVANDO N unid.", e.g. "LEVANDO 8/12 unid."):
   - Put the regular unit price in `regular_price`.
   - Put the promotional unit price in `club_price`.
   - Set `min_quantity` to N (integer).
   - Set `club_type` to "save_ganhe" (or "nosso_cartao" if stated) when restricted to a club.
   - Put any purchase limit (e.g. "64 unidades por CPF") in `limit_per_customer`.
4. Extract `previous_price` only if an explicit "de R$ X por R$ Y" price is shown.
5. Extract `item_valid_until` in ISO YYYY-MM-DD format if the item is inside a special box with a
   different validity date from the general flyer (e.g. "validas ate sabado - 12/12/2026").
6. Extract `pdf_valid_from` and `pdf_valid_until` in ISO YYYY-MM-DD format if visible.
7. Extract store restrictions:
   - If a footer or cover note restricts the entire flyer for Sao Carlos
     (e.g. "Sao Carlos (lojas 29, 35)"), put the 2-digit store numbers in `campaign_only_stores`.
   - If an individual item has a store restriction ("somente lojas ..."), put 2-digit numbers in
     `only_stores` and set `store_scope` to "specific".
8. Provide a realistic `confidence` score between 0.0 and 1.0.
""".strip()

_CONTAINER_START_RE = re.compile(
    r"<div\b[^>]*class=[\"'][^\"']*containerJornalFiles[^\"']*[\"'][^>]*>",
    re.IGNORECASE,
)
_ANCHOR_RE = re.compile(
    r"<a\b([^>]*)href=[\"']([^\"']+\.pdf(?:\?[^\"']*)?)[\"']([^>]*)>(.*?)</a>",
    re.IGNORECASE | re.DOTALL,
)
_TITLE_RE = re.compile(
    r"<p\b[^>]*class=[\"'][^\"']*jornalFileTitle[^\"']*[\"'][^>]*>(.*?)</p>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_RANGE_SAME_MONTH_RE = re.compile(
    r"\b(?:de\s+)?(\d{1,2})\s+a\s+(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b",
    re.IGNORECASE,
)
_RANGE_FULL_RE = re.compile(
    r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\s+a\s+(\d{1,2})/(\d{1,2})/(\d{2,4})\b",
    re.IGNORECASE,
)
_SINGLE_FULL_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_MEASURE_RE = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(kg|g|mg|ml|l|un|unid|rolos?)\b", re.IGNORECASE)
_STOP_TOKENS = frozenset(
    {"a", "com", "da", "das", "de", "do", "dos", "e", "em", "o", "para", "sem"}
)


@dataclass(frozen=True)
class SavegnagoFlyerListingItem:
    """Metadata for one active Savegnago flyer discovered on `/saocarlos`."""

    campaign_key: str
    title: str
    pdf_url: str
    html_valid_until: str | None = None


def _clean_text(raw_html: str) -> str:
    """Strip HTML tags, unescape entities, and collapse whitespace."""
    without_tags = _TAG_RE.sub(" ", raw_html)
    unescaped = html.unescape(without_tags)
    return _WHITESPACE_RE.sub(" ", unescaped).strip()


def _parse_br_date_to_iso(day_str: str, month_str: str, year_str: str) -> str | None:
    """Convert day/month/year strings into an ISO YYYY-MM-DD date when valid."""
    day = int(day_str)
    month = int(month_str)
    year = int(year_str)
    if year < 100:
        year += 2000
    try:
        return datetime(year, month, day, tzinfo=UTC).date().isoformat()
    except ValueError:
        return None


def _campaign_key_from_title_or_url(title: str, pdf_url: str) -> str:
    """Derive a stable campaign slug from the flyer title or URL stem."""
    key = slugify(title)
    if key:
        return key
    stem = Path(urlparse(pdf_url).path).stem
    stem_key = slugify(stem)
    return stem_key or hashlib.sha1(pdf_url.encode("utf-8")).hexdigest()[:16]


def parse_flyer_listing_html(
    html_text: str,
    *,
    listing_url: str,
) -> list[SavegnagoFlyerListingItem]:
    """Extract active Savegnago PDF flyer links and titles from `/saocarlos`."""
    search_html = html_text
    container_match = _CONTAINER_START_RE.search(html_text)
    if container_match is not None:
        search_html = html_text[container_match.start() :]

    items: list[SavegnagoFlyerListingItem] = []
    seen_urls: set[str] = set()

    for match in _ANCHOR_RE.finditer(search_html):
        # Preserve raw percent-encoding (e.g. %1F%1F) exactly as published.
        raw_href = html.unescape(match.group(2)).strip()
        pdf_url = urljoin(listing_url, raw_href)
        if pdf_url in seen_urls:
            continue
        seen_urls.add(pdf_url)

        inner_html = match.group(4)
        title_match = _TITLE_RE.search(inner_html)
        if title_match is not None:
            title = _clean_text(title_match.group(1))
        else:
            cleaned_inner = _clean_text(inner_html)
            if cleaned_inner and cleaned_inner.lower() not in {
                "clique e confira",
                "baixar",
                "download",
                "pdf",
            }:
                title = cleaned_inner
            else:
                stem = Path(urlparse(pdf_url).path).stem
                title = stem.replace("_", " ").replace("-", " ").strip()

        title = title or "Savegnago Flyer"
        items.append(
            SavegnagoFlyerListingItem(
                campaign_key=_campaign_key_from_title_or_url(title, pdf_url),
                title=title,
                pdf_url=pdf_url,
                html_valid_until=None,
            )
        )

    return items


def filter_enabled_campaigns(
    items: Sequence[SavegnagoFlyerListingItem],
    enabled_campaigns: Sequence[str],
) -> list[SavegnagoFlyerListingItem]:
    """Filter discovered flyers by configured campaign keys or titles."""
    if not enabled_campaigns:
        return list(items)
    tokens = [token.strip().lower() for token in enabled_campaigns if token.strip()]
    return [
        item
        for item in items
        if any(
            token in item.campaign_key.lower() or token in item.title.lower()
            for token in tokens
        )
    ]


def extract_pdf_text(pdf_source: bytes | Path) -> str:
    """Extract embedded text from all pages of a PDF for auxiliary date checks."""
    doc = (
        pymupdf.open(str(pdf_source))
        if isinstance(pdf_source, Path)
        else pymupdf.open(stream=pdf_source, filetype="pdf")
    )
    try:
        return "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()


def extract_dates_from_pdf_text(
    text: str,
    *,
    reference_year: int | None = None,
) -> tuple[str | None, str | None]:
    """Extract `(valid_from, valid_until)` ISO dates from native PDF text."""
    default_year = str(reference_year if reference_year is not None else datetime.now(UTC).year)

    full_range = _RANGE_FULL_RE.findall(text)
    if full_range:
        d1, m1, y1, d2, m2, y2 = full_range[-1]
        return (
            _parse_br_date_to_iso(d1, m1, y1 or y2),
            _parse_br_date_to_iso(d2, m2, y2),
        )

    same_month = _RANGE_SAME_MONTH_RE.findall(text)
    if same_month:
        d1, d2, month, year = same_month[-1]
        yr = year or default_year
        return (
            _parse_br_date_to_iso(d1, month, yr),
            _parse_br_date_to_iso(d2, month, yr),
        )

    single_full = _SINGLE_FULL_DATE_RE.findall(text)
    if single_full:
        d, m, y = single_full[-1]
        return None, _parse_br_date_to_iso(d, m, y)

    return None, None


def parse_iso_datetime(date_str: str | None, *, end_of_day: bool = False) -> datetime | None:
    """Parse an ISO YYYY-MM-DD date string into a UTC datetime."""
    if not date_str:
        return None
    try:
        parsed_date = datetime.strptime(date_str.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    if end_of_day:
        return datetime(
            parsed_date.year, parsed_date.month, parsed_date.day, 23, 59, 59, tzinfo=UTC
        )
    return datetime(parsed_date.year, parsed_date.month, parsed_date.day, 0, 0, 0, tzinfo=UTC)


def normalize_club_type(raw_club_type: str | None) -> str | None:
    """Normalize Savegnago loyalty program names to canonical `club_type` values."""
    if not raw_club_type:
        return None
    cleaned = slugify(raw_club_type).replace("-", "_")
    if not cleaned:
        return None
    if "save" in cleaned and "ganhe" in cleaned:
        return "save_ganhe"
    if "nosso" in cleaned and "cartao" in cleaned:
        return "nosso_cartao"
    return cleaned


def resolve_sao_carlos_stores(
    only_stores: Sequence[str],
    exclude_stores: Sequence[str],
    *,
    campaign_only_stores: Sequence[str] = (),
    store_numbers: Sequence[str],
    store_scope: StoreScope = "all",
) -> tuple[StoreScope, list[str]]:
    """Resolve eligible Sao Carlos store region keys from item and flyer restrictions."""
    if only_stores:
        allowed = set(only_stores)
        if campaign_only_stores:
            allowed &= set(campaign_only_stores)
        eligible = [f"store-{num}" for num in store_numbers if num in allowed]
        return "specific", eligible

    if campaign_only_stores:
        allowed = set(campaign_only_stores) - set(exclude_stores)
        eligible = [f"store-{num}" for num in store_numbers if num in allowed]
        return "specific", eligible

    if exclude_stores:
        excluded = set(exclude_stores)
        eligible = [f"store-{num}" for num in store_numbers if num not in excluded]
        return "specific", eligible

    if store_scope == "unknown":
        return "unknown", []

    return "all", [f"store-{num}" for num in store_numbers]


def merged_items_to_raw_offers(
    merged_items: Sequence[MergedFlyerItem],
    *,
    listing_item: SavegnagoFlyerListingItem,
    sao_carlos_stores: Sequence[str],
    fallback_valid_from: str | None = None,
    fallback_valid_until: str | None = None,
) -> list[RawOffer]:
    """Convert merged Savegnago flyer items into `RawOffer` instances for ingestion."""
    offers: list[RawOffer] = []
    for merged in merged_items:
        item = merged.item
        resolved_scope, store_region_keys = resolve_sao_carlos_stores(
            item.only_stores,
            item.exclude_stores,
            campaign_only_stores=merged.campaign_only_stores,
            store_numbers=sao_carlos_stores,
            store_scope=item.store_scope,
        )
        if resolved_scope == "specific" and not store_region_keys:
            continue

        regular_price = item.regular_price
        club_price = item.club_price
        if regular_price is None or regular_price <= 0:
            if item.requires_membership and club_price is not None and club_price > 0:
                raw_current: Decimal | float = Decimal(str(club_price))
                raw_club: Decimal | float | None = None
            else:
                continue
        else:
            raw_current = Decimal(str(regular_price))
            raw_club = (
                Decimal(str(club_price))
                if club_price is not None and 0 < club_price < regular_price
                else None
            )

        valid_from = parse_iso_datetime(
            merged.pdf_valid_from or fallback_valid_from,
            end_of_day=False,
        )
        valid_until_str = item.item_valid_until or merged.pdf_valid_until or fallback_valid_until
        valid_until = parse_iso_datetime(valid_until_str, end_of_day=True)

        needs_review = merged.needs_review
        review_reason = merged.review_reason
        if valid_until is None:
            needs_review = True
            review_reason = (
                f"{review_reason}; missing validity date"
                if review_reason
                else "missing validity date"
            )

        campaign_tags = [listing_item.title]
        limit_per_customer = item.limit_per_customer
        if item.min_quantity is not None and item.min_quantity > 1:
            campaign_tags.append(f"Levando {item.min_quantity}+ unid.")
            if not limit_per_customer:
                limit_per_customer = f"Levando {item.min_quantity} unid."

        offers.append(
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key=None,
                store_region_keys=store_region_keys,
                channel="physical",
                campaign_key=listing_item.campaign_key,
                store_scope=resolved_scope,
                name=item.name,
                description=item.notes,
                brand=item.brand,
                unit=item.unit or "un",
                category_path=[item.category] if item.category else [],
                raw_current_price=raw_current,
                raw_previous_price=item.previous_price,
                raw_club_price=raw_club,
                club_type=normalize_club_type(item.club_type),
                requires_membership=item.requires_membership,
                limit_per_customer=limit_per_customer,
                valid_from=valid_from,
                valid_until=valid_until,
                campaign_tags=campaign_tags,
                confidence=item.confidence,
                needs_review=needs_review,
                review_reason=review_reason,
                source_url=listing_item.pdf_url,
            )
        )
    return offers


@dataclass(frozen=True)
class CatalogMetadata:
    """Existing online catalog metadata used to enrich physical flyer offers."""

    name: str
    brand: str | None
    dedup_key: str
    ean: str | None
    image_url: str | None


def load_vtex_catalog_metadata(
    conn: sqlite3.Connection,
    supermarket_id: int,
) -> list[CatalogMetadata]:
    """Load `ean` and `image_url` metadata from existing supermarket products."""
    rows = conn.execute(
        """
        SELECT name, brand, dedup_key, ean, image_url
        FROM products
        WHERE supermarket_id = ?
          AND (ean IS NOT NULL OR image_url IS NOT NULL)
        """,
        (supermarket_id,),
    ).fetchall()
    return [
        CatalogMetadata(
            name=row["name"],
            brand=row["brand"],
            dedup_key=row["dedup_key"],
            ean=row["ean"],
            image_url=row["image_url"],
        )
        for row in rows
    ]


def _extract_measure(text: str) -> str | None:
    """Extract normalized weight/volume/count measure (e.g. '500g', '1kg', '350ml')."""
    match = _MEASURE_RE.search(text)
    if match is None:
        return None
    amount = match.group(1).replace(",", ".")
    if "." in amount:
        amount = amount.rstrip("0").rstrip(".")
    unit = match.group(2).lower()
    if unit.startswith("unid"):
        unit = "un"
    elif unit.startswith("rolo"):
        unit = "rolos"
    return f"{amount}{unit}"


def _significant_tokens(text: str) -> set[str]:
    """Return normalized non-stopword tokens of length >= 2 for canonical matching."""
    slug = _normalize_key_part(text)
    return {
        token
        for token in slug.split("-")
        if len(token) >= 2 and token not in _STOP_TOKENS
    }


def enrich_offers_from_catalog(
    offers: Sequence[RawOffer],
    catalog: Sequence[CatalogMetadata],
) -> list[RawOffer]:
    """Conservatively enrich `ean` and `image_url` from existing VTEX catalog rows."""
    if not catalog:
        return list(offers)

    by_dedup_key: dict[str, CatalogMetadata] = {entry.dedup_key: entry for entry in catalog}
    by_brand: dict[str, list[CatalogMetadata]] = {}
    for entry in catalog:
        brand_key = _normalize_key_part(entry.brand)
        if brand_key:
            by_brand.setdefault(brand_key, []).append(entry)

    enriched: list[RawOffer] = []
    for offer in offers:
        if offer.ean is not None and offer.image_url is not None:
            enriched.append(offer)
            continue

        dedup_key = make_dedup_key(offer.name, offer.brand, offer.unit)
        match = by_dedup_key.get(dedup_key)

        if match is None and offer.brand:
            brand_key = _normalize_key_part(offer.brand)
            candidates = by_brand.get(brand_key, [])
            if candidates:
                offer_measure = _extract_measure(f"{offer.name} {offer.unit}")
                offer_tokens = _significant_tokens(offer.name)
                if offer_tokens:
                    filtered = [
                        cand
                        for cand in candidates
                        if (
                            offer_measure is None
                            or _extract_measure(cand.name) == offer_measure
                        )
                        and offer_tokens <= _significant_tokens(cand.name)
                    ]
                    if len(filtered) == 1:
                        match = filtered[0]

        if match is None:
            enriched.append(offer)
            continue

        updates: dict[str, str] = {}
        if offer.ean is None and match.ean:
            updates["ean"] = match.ean
        if offer.image_url is None and match.image_url:
            updates["image_url"] = match.image_url
        enriched.append(offer.model_copy(update=updates) if updates else offer)

    return enriched
