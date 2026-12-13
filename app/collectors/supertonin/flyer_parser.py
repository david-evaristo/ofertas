"""HTML listing parser and offer conversion for Super Tonin physical flyers."""

import hashlib
import html
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from urllib.parse import urljoin, urlparse

from app.domain.exceptions import CollectorError
from app.domain.schemas import RawOffer, StoreScope
from app.processing.categories import slugify
from app.processing.flyer_extractor import MergedFlyerItem

logger = logging.getLogger(__name__)

SUPERTONIN_PROMPT_VERSION = "supertonin-v1"

SUPERTONIN_EXTRA_INSTRUCTIONS = """
Super Tonin (Tonin Superatacado) specific rules:
1. Blue/yellow badge "CLIENTE MEU TONIN PAGA": set `club_type` to "meu_tonin".
   When it is the ONLY price shown for the item, set `requires_membership` to true,
   put the price in `club_price`, and leave `regular_price` null.
   When both a non-member price and a Meu Tonin price are shown, put the non-member
   price in `regular_price`, the Meu Tonin price in `club_price`, and set
   `requires_membership` to false.
2. Combo / wholesale offers ("NA COMPRA X UNID. VOCE PAGA Y", "A PARTIR DE X UNID."):
   - Put the "PRECO FORA DO COMBO" (standalone unit price) in `regular_price`.
   - Put the promotional unit price inside the combo in `combo_unit_price`.
   - Set `min_quantity` to X (integer).
   - Put a concise description (e.g. "Leve 6 Pague 4") in `combo_description`.
3. Put caveats like "EXCETO BANDEJA" or "Informe o CPF no caixa" in `notes`,
   and purchase limits like "Limite por CPF: 8 combos" in `limit_per_customer`.
4. If the flyer declares "EXCLUSIVO NO SITE" or "SOMENTE NO SITE" without indicating
   in-store purchase, set `is_online_only` to true on the band extraction.
""".strip()

_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_BOX_START_RE = re.compile(
    r"<div\b[^>]*class=[\"'][^\"']*box-ofertas[^\"']*[\"'][^>]*>",
    re.IGNORECASE,
)
_PDF_ANCHOR_RE = re.compile(
    r"<a\b[^>]*href=[\"']([^\"']+\.pdf(?:\?[^\"']*)?)[\"'][^>]*>",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_VALIDITY_RE = re.compile(
    r"VALIDADE\s+DA\s+OFERTA\s*:\s*(\d{2}/\d{2}/\d{4})\s*A\s*(\d{2}/\d{2}/\d{4})",
    re.IGNORECASE,
)
_OFFER_PATH_RE = re.compile(
    r"/admin/uploads/offers/(\d{8})/([^/]+)/",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SupertoninFlyerListingItem:
    """Metadata for one active Super Tonin flyer discovered on `/ofertas`."""

    campaign_key: str
    title: str
    pdf_url: str
    html_valid_from: str | None = None
    html_valid_until: str | None = None


def _clean_text(raw_html: str) -> str:
    """Strip HTML tags, unescape entities, and collapse whitespace."""
    without_tags = _TAG_RE.sub(" ", raw_html)
    unescaped = html.unescape(without_tags)
    return _WHITESPACE_RE.sub(" ", unescaped).strip()


def _parse_br_date_to_iso(date_str: str) -> str | None:
    """Convert a DD/MM/YYYY date string into an ISO YYYY-MM-DD date."""
    try:
        return datetime.strptime(date_str.strip(), "%d/%m/%Y").date().isoformat()
    except ValueError:
        return None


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


def _build_campaign_key(title: str, pdf_url: str) -> str:
    """Build a collision-free campaign key incorporating the upload folder ID."""
    path = urlparse(pdf_url).path
    title_slug = slugify(title) or slugify(Path(path).stem) or "flyer"
    match = _OFFER_PATH_RE.search(path)
    if match:
        date_part = match.group(1)
        folder_part = match.group(2).split("_", 1)[0]
        folder_slug = slugify(folder_part) or hashlib.sha1(path.encode("utf-8")).hexdigest()[:8]
        return f"{date_part}-{folder_slug}-{title_slug}"
    url_hash = hashlib.sha1(pdf_url.encode("utf-8")).hexdigest()[:10]
    return f"{url_hash}-{title_slug}"


def validate_sao_carlos_page(html_text: str) -> None:
    """Verify that the fetched `/ofertas` HTML reflects the Sao Carlos store."""
    normalized = slugify(_clean_text(html_text))
    if "sao-carlos" not in normalized:
        raise CollectorError(
            "Super Tonin flyer page does not reflect Sao Carlos store selection"
        )


def parse_flyer_listing_html(
    html_text: str,
    *,
    listing_url: str,
    validate_store: bool = True,
) -> list[SupertoninFlyerListingItem]:
    """Extract active PDF flyer metadata from the `/ofertas` HTML page."""
    if validate_store:
        validate_sao_carlos_page(html_text)

    cleaned_html = _COMMENT_RE.sub("", html_text)
    matches = list(_BOX_START_RE.finditer(cleaned_html))
    items: list[SupertoninFlyerListingItem] = []
    seen_keys: set[str] = set()

    for idx, match in enumerate(matches):
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(cleaned_html)
        card_html = cleaned_html[start:end]

        anchor = _PDF_ANCHOR_RE.search(card_html)
        if anchor is None:
            continue
        pdf_url = urljoin(listing_url, anchor.group(1).strip())

        card_text = _clean_text(card_html)
        valid_from: str | None = None
        valid_until: str | None = None
        validity_match = _VALIDITY_RE.search(card_text)
        if validity_match:
            valid_from = _parse_br_date_to_iso(validity_match.group(1))
            valid_until = _parse_br_date_to_iso(validity_match.group(2))
            title_raw = card_text[: validity_match.start()].strip()
        else:
            title_raw = card_text

        title = title_raw.strip(" -|") or Path(urlparse(pdf_url).path).stem or "Ofertas"
        campaign_key = _build_campaign_key(title, pdf_url)
        if campaign_key in seen_keys:
            continue
        seen_keys.add(campaign_key)

        items.append(
            SupertoninFlyerListingItem(
                campaign_key=campaign_key,
                title=title,
                pdf_url=pdf_url,
                html_valid_from=valid_from,
                html_valid_until=valid_until,
            )
        )

    return items


def filter_enabled_campaigns(
    items: Sequence[SupertoninFlyerListingItem],
    enabled_campaigns: Sequence[str],
) -> list[SupertoninFlyerListingItem]:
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


def normalize_club_type(raw_club_type: str | None) -> str | None:
    """Normalize Super Tonin loyalty program names to canonical `club_type` values."""
    if not raw_club_type:
        return None
    cleaned = slugify(raw_club_type).replace("-", "_")
    if not cleaned:
        return None
    if "tonin" in cleaned:
        return "meu_tonin"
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


def _format_percent(normal_price: Decimal, offer_price: Decimal) -> str | None:
    """Format the combo percentage discount when the offer price is strictly lower."""
    if normal_price <= 0 or offer_price >= normal_price:
        return None
    pct = ((normal_price - offer_price) / normal_price) * Decimal("100")
    rounded = pct.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if rounded == rounded.to_integral_value():
        return str(int(rounded))
    return str(rounded)


def _format_brl(value: Decimal) -> str:
    """Format a Decimal amount as Brazilian currency text (e.g. `R$ 5,30`)."""
    quantized = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"R$ {str(quantized).replace('.', ',')}"


def is_online_only_flyer(
    listing_item: SupertoninFlyerListingItem,
    merged_items: Sequence[MergedFlyerItem],
) -> bool:
    """Return whether a flyer is exclusive to the e-commerce website."""
    if any(item.is_online_only for item in merged_items):
        return True
    title_slug = slugify(listing_item.title)
    return "exclusivo-no-site" in title_slug or "somente-no-site" in title_slug


def merged_items_to_raw_offers(
    merged_items: Sequence[MergedFlyerItem],
    *,
    listing_item: SupertoninFlyerListingItem,
    sao_carlos_stores: Sequence[str],
    fallback_valid_from: str | None = None,
    fallback_valid_until: str | None = None,
) -> list[RawOffer]:
    """Convert merged Super Tonin flyer items into `RawOffer` instances for ingestion."""
    if is_online_only_flyer(listing_item, merged_items):
        logger.info(
            "Skipping online-only flyer %s (%s) for physical channel",
            listing_item.campaign_key,
            listing_item.title,
        )
        return []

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
        combo_unit_price = item.combo_unit_price
        is_combo = item.min_quantity is not None and item.min_quantity > 1

        needs_review = merged.needs_review
        review_reason = merged.review_reason
        campaign_tags = [listing_item.title]

        if is_combo:
            if regular_price is not None and regular_price > 0:
                raw_current = Decimal(str(regular_price))
            elif combo_unit_price is not None and combo_unit_price > 0:
                raw_current = Decimal(str(combo_unit_price))
                needs_review = True
                missing_reason = "combo offer missing regular unit price"
                if not review_reason or missing_reason not in review_reason:
                    review_reason = (
                        f"{review_reason}; {missing_reason}"
                        if review_reason
                        else missing_reason
                    )
            else:
                continue

            raw_club = (
                Decimal(str(club_price))
                if club_price is not None and 0 < club_price < float(raw_current)
                else None
            )

            if combo_unit_price is not None and 0 < combo_unit_price < float(raw_current):
                combo_dec = Decimal(str(combo_unit_price))
                combo_label = item.combo_description or f"Leve {item.min_quantity}+"
                campaign_tags.append(f"{combo_label} ({_format_brl(combo_dec)}/un)")
                pct = _format_percent(raw_current, combo_dec)
                if pct is not None:
                    campaign_tags.append(f"{pct}% a partir da {item.min_quantity}ª unidade")
        else:
            if regular_price is None or regular_price <= 0:
                if item.requires_membership and club_price is not None and club_price > 0:
                    raw_current = Decimal(str(club_price))
                    raw_club = None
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
            listing_item.html_valid_from or merged.pdf_valid_from or fallback_valid_from,
            end_of_day=False,
        )
        valid_until_str = (
            item.item_valid_until
            or listing_item.html_valid_until
            or merged.pdf_valid_until
            or fallback_valid_until
        )
        valid_until = parse_iso_datetime(valid_until_str, end_of_day=True)

        if valid_until is None:
            needs_review = True
            review_reason = (
                f"{review_reason}; missing validity date"
                if review_reason
                else "missing validity date"
            )

        club_type = normalize_club_type(item.club_type)
        if club_type is None and (raw_club is not None or item.requires_membership):
            club_type = "meu_tonin"

        offers.append(
            RawOffer(
                supermarket_slug="supertonin",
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
                club_type=club_type,
                requires_membership=item.requires_membership,
                limit_per_customer=item.limit_per_customer,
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
