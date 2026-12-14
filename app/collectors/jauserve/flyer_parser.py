"""HTML listing parser, PDF storage helpers, and offer conversion for Jaú Serve flyers."""

import hashlib
import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin, urlparse

from app.domain.schemas import RawOffer, StoreScope
from app.processing.categories import slugify
from app.processing.flyer_extractor import MergedFlyerItem
from app.processing.pdf_slicer import cleanup_expired_flyers, save_flyer_pdf

__all__ = [
    "FlyerListingItem",
    "JAUSERVE_EXTRACTION_PROMPT",
    "JAUSERVE_PROMPT_VERSION",
    "cleanup_expired_flyers",
    "extract_valid_until_from_text",
    "filter_enabled_campaigns",
    "merged_items_to_raw_offer_pairs",
    "merged_items_to_raw_offers",
    "parse_flyer_listing_html",
    "parse_iso_datetime",
    "resolve_sao_carlos_stores",
    "save_flyer_pdf",
]

_PDF_LINK_RE = re.compile(
    r"<a\b[^>]*href=[\"']([^\"']+\.pdf(?:\?[^\"']*)?)[\"'][^>]*>(.*?)</a>",
    re.IGNORECASE | re.DOTALL,
)
_CARD_TITLE_RE = re.compile(
    r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_FULL_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_SHORT_DATE_RE = re.compile(
    r"(?:ate|até|valido ate|válido até|a)\s+(\d{1,2})/(\d{1,2})\b",
    re.IGNORECASE,
)

JAUSERVE_PROMPT_VERSION = "jauserve-v1"
JAUSERVE_EXTRACTION_PROMPT = """
You are extracting structured retail offers from a Brazilian Jau Serve supermarket flyer image band.
Extract every product offer whose name and price are legible in this band.
Rules:
1. `regular_price` must be the price available to all customers (non-club price).
2. If there is a conditional loyalty/card price (e.g. "Clube Plus", "Jau Serve Plus", "JS Card"),
   put that lower price in `club_price` and set `club_type` to "jauserve_plus" or "js_card".
   If an offer is exclusively for club members with no non-club price, set `requires_membership`
   to true and put the price in `club_price` (leave `regular_price` null).
3. Extract `previous_price` only if an explicit "de R$ X por R$ Y" price is shown.
4. Extract `limit_per_customer` (e.g. "3 unidades por cliente") if stated.
5. Extract store restrictions: if a badge or note says "somente lojas ..." put 2-digit store
   numbers in `only_stores` and set `store_scope` to "specific"; if it says "exceto lojas ..."
   put 2-digit numbers in `exclude_stores` and set `store_scope` to "specific"; otherwise set
   `store_scope` to "all" (or "unknown" if a restriction is illegible).
6. Extract `pdf_valid_from` and `pdf_valid_until` in ISO YYYY-MM-DD format if visible.
7. Brand: fill `brand` whenever a brand is legible on the package label, logo, or title.
   Do not repeat the brand inside `name` when it is already placed in `brand`.
8. Product photo box (`image_bbox`): return `[x0, y0, x1, y1]` normalized to 0-1000 integers
   relative to the received band image, tightly framing ONLY the product photo itself.
   Exclude price tags, discount badges, borders, and promotional text.
   Return null if there is no isolated product photo.
9. Provide a realistic `confidence` score between 0.0 and 1.0.
""".strip()


@dataclass(frozen=True)
class FlyerListingItem:
    """Metadata for one active flyer discovered on the city listing page."""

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


def extract_valid_until_from_text(
    text: str,
    *,
    reference_year: int | None = None,
) -> str | None:
    """Extract the expiration date (YYYY-MM-DD) from Brazilian flyer text."""
    full_matches = _FULL_DATE_RE.findall(text)
    if full_matches:
        day, month, year = full_matches[-1]
        return _parse_br_date_to_iso(day, month, year)

    short_matches = _SHORT_DATE_RE.findall(text)
    if short_matches:
        day, month = short_matches[-1]
        year_val = reference_year if reference_year is not None else datetime.now(UTC).year
        return _parse_br_date_to_iso(day, month, str(year_val))

    return None


def _campaign_key_from_pdf_url(pdf_url: str) -> str:
    """Derive a stable campaign slug from a flyer PDF URL."""
    stem = Path(urlparse(pdf_url).path).stem
    key = slugify(stem)
    return key or hashlib.sha1(pdf_url.encode("utf-8")).hexdigest()[:16]


def parse_flyer_listing_html(
    html_text: str,
    *,
    listing_url: str,
    reference_year: int | None = None,
) -> list[FlyerListingItem]:
    """Extract active flyer PDF links, titles, and HTML expiration dates."""
    items: list[FlyerListingItem] = []
    seen_urls: set[str] = set()

    for match in _PDF_LINK_RE.finditer(html_text):
        raw_href = html.unescape(match.group(1)).strip()
        pdf_url = urljoin(listing_url, raw_href)
        if pdf_url in seen_urls:
            continue
        seen_urls.add(pdf_url)

        # Bound the context window to the enclosing card so dates from adjacent
        # flyer cards do not bleed into the current PDF entry.
        raw_start = max(0, match.start() - 600)
        prev_end = max(
            html_text.rfind("</article>", 0, match.start()),
            html_text.rfind("</a>", 0, match.start()),
        )
        context_start = max(raw_start, prev_end + 4 if prev_end != -1 else 0)
        raw_end = min(len(html_text), match.end() + 400)
        next_card = html_text.find("</article>", match.end())
        context_end = min(raw_end, next_card) if next_card != -1 else raw_end
        context_html = html_text[context_start:context_end]
        context_text = _clean_text(context_html)

        link_text = _clean_text(match.group(2))
        headings = _CARD_TITLE_RE.findall(html_text[context_start:match.start()])
        heading_text = _clean_text(headings[-1]) if headings else ""

        title = heading_text or (
            link_text
            if link_text and link_text.lower() not in {"baixar", "ver tabloide", "download", "pdf"}
            else Path(urlparse(pdf_url).path).stem.replace("_", " ").replace("-", " ").strip()
        )
        valid_until = extract_valid_until_from_text(
            context_text,
            reference_year=reference_year,
        )
        items.append(
            FlyerListingItem(
                campaign_key=_campaign_key_from_pdf_url(pdf_url),
                title=title or "Tabloide Jau Serve",
                pdf_url=pdf_url,
                html_valid_until=valid_until,
            )
        )

    return items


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


def filter_enabled_campaigns(
    items: Sequence[FlyerListingItem],
    enabled_campaigns: Sequence[str],
) -> list[FlyerListingItem]:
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


def resolve_sao_carlos_stores(
    only_stores: Sequence[str],
    exclude_stores: Sequence[str],
    *,
    store_numbers: Sequence[str],
    store_scope: StoreScope = "all",
) -> tuple[StoreScope, list[str]]:
    """Resolve eligible Sao Carlos store region keys from flyer store badges."""
    if only_stores:
        allowed = set(only_stores)
        eligible = [f"store-{num}" for num in store_numbers if num in allowed]
        return "specific", eligible

    if exclude_stores:
        excluded = set(exclude_stores)
        eligible = [f"store-{num}" for num in store_numbers if num not in excluded]
        return "specific", eligible

    if store_scope == "unknown":
        return "unknown", []

    return "all", [f"store-{num}" for num in store_numbers]


def merged_items_to_raw_offer_pairs(
    merged_items: Sequence[MergedFlyerItem],
    *,
    listing_item: FlyerListingItem,
    sao_carlos_stores: Sequence[str],
) -> list[tuple[MergedFlyerItem, RawOffer]]:
    """Convert merged flyer items into `(MergedFlyerItem, RawOffer)` pairs."""
    pairs: list[tuple[MergedFlyerItem, RawOffer]] = []
    for merged in merged_items:
        item = merged.item
        resolved_scope, store_region_keys = resolve_sao_carlos_stores(
            item.only_stores,
            item.exclude_stores,
            store_numbers=sao_carlos_stores,
            store_scope=item.store_scope,
        )
        if resolved_scope == "specific" and not store_region_keys:
            # Offer applies exclusively to stores outside Sao Carlos.
            continue

        regular_price = item.regular_price
        club_price = item.club_price
        if regular_price is None or regular_price <= 0:
            if item.requires_membership and club_price is not None and club_price > 0:
                # Club-only offers have no non-member price; promote club_price to
                # current_price and clear club_price to satisfy `club_price < current_price`.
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

        valid_from = parse_iso_datetime(merged.pdf_valid_from, end_of_day=False)
        # Prefer the authoritative HTML listing expiration date when present, since
        # flyer PDFs frequently omit the year and vision models may guess a past year.
        valid_until = parse_iso_datetime(
            listing_item.html_valid_until or merged.pdf_valid_until,
            end_of_day=True,
        )

        pairs.append(
            (
                merged,
                RawOffer(
                    supermarket_slug="jauserve",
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
                    club_type=item.club_type,
                    requires_membership=item.requires_membership,
                    limit_per_customer=item.limit_per_customer,
                    valid_from=valid_from,
                    valid_until=valid_until,
                    campaign_tags=[listing_item.title],
                    confidence=item.confidence,
                    needs_review=merged.needs_review,
                    review_reason=merged.review_reason,
                    source_url=listing_item.pdf_url,
                ),
            )
        )
    return pairs


def merged_items_to_raw_offers(
    merged_items: Sequence[MergedFlyerItem],
    *,
    listing_item: FlyerListingItem,
    sao_carlos_stores: Sequence[str],
) -> list[RawOffer]:
    """Convert merged flyer items into `RawOffer` instances for ingestion."""
    return [
        offer
        for _, offer in merged_items_to_raw_offer_pairs(
            merged_items,
            listing_item=listing_item,
            sao_carlos_stores=sao_carlos_stores,
        )
    ]

