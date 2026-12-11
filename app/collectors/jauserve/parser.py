"""Convert Jaú Serve product tiles extracted from the DOM into `RawOffer` instances."""

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urljoin

from app.domain.schemas import RawOffer
from app.processing.prices import parse_price

DEFAULT_SUPERMARKET_SLUG = "jauserve"
DEFAULT_BASE_URL = "https://www.jauserve.com.br"
DEFAULT_CATEGORY_PATH = "Promocoes e Ofertas"
VALID_GTIN_LENGTHS = frozenset({8, 12, 13, 14})

Tile = Mapping[str, Any]


def _text(value: object) -> str | None:
    """Normalize an optional scalar value into a trimmed string."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _text_list(value: object) -> list[str]:
    """Normalize a scalar or list of values into unique trimmed strings."""
    if isinstance(value, str):
        candidates: list[object] = [value]
    elif isinstance(value, (list, tuple)):
        candidates = list(value)
    else:
        candidates = []

    items: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        text = _text(candidate)
        if text is not None and text not in seen:
            seen.add(text)
            items.append(text)
    return items


def _absolute_url(value: str | None, base_url: str) -> str | None:
    """Return an absolute URL when a value is present."""
    if value is None:
        return None
    return urljoin(f"{base_url.rstrip('/')}/", value)


def _ean_from_pid(pid: str | None) -> str | None:
    """Return the pid as an EAN candidate when it is an 8, 12, 13, or 14-digit code."""
    if pid is not None and len(pid) in VALID_GTIN_LENGTHS and pid.isdigit():
        return pid
    return None


def _has_discount(current_price: object, previous_price: object) -> bool:
    """Return whether the previous price is strictly above the current price."""
    current = parse_price(current_price)  # type: ignore[arg-type]
    previous = parse_price(previous_price)  # type: ignore[arg-type]
    return current is not None and previous is not None and previous > current


def _parse_tile(
    tile: Tile,
    *,
    supermarket_slug: str,
    store_region_key: str | None,
    category_path: Sequence[str],
    base_url: str,
) -> RawOffer | None:
    """Convert one extracted tile into a `RawOffer`, or None when unusable."""
    pid = _text(tile.get("pid"))
    name = _text(tile.get("name"))
    current_price = tile.get("current_price")

    if name is None or current_price is None:
        return None

    href = _text(tile.get("href"))
    source_url = _absolute_url(href, base_url)
    if source_url is None and pid is not None:
        source_url = f"{base_url.rstrip('/')}/{pid}.html"

    tags = _text_list(tile.get("promo_tags"))
    for message in _text_list(tile.get("offer_messages")):
        if message not in tags:
            tags.append(message)

    return RawOffer(
        supermarket_slug=supermarket_slug,
        store_region_key=store_region_key,
        external_id=pid,
        sku_id=_text(tile.get("item_id")),
        ean=_ean_from_pid(pid),
        name=name,
        brand=None,
        unit=None,
        image_url=_absolute_url(_text(tile.get("image_url")), base_url),
        category_path=list(category_path),
        raw_current_price=current_price,  # type: ignore[arg-type]
        raw_previous_price=tile.get("previous_price"),  # type: ignore[arg-type]
        valid_until=None,
        campaign_tags=tags,
        source_url=source_url or base_url,
    )


def parse_tiles(
    tiles: Sequence[Tile],
    *,
    supermarket_slug: str = DEFAULT_SUPERMARKET_SLUG,
    store_region_key: str | None = None,
    category_path: Sequence[str] = (DEFAULT_CATEGORY_PATH,),
    base_url: str = DEFAULT_BASE_URL,
    only_discounted: bool = False,
) -> list[RawOffer]:
    """Parse DOM-extracted tiles into raw offers, deduplicating by product id.

    Tiles without a name or current price are skipped. The returned offers are
    not normalized yet; `app.processing.normalizer.normalize_offer` performs
    cleanup, price conversion, and hash generation.
    """
    offers: list[RawOffer] = []
    seen: set[str] = set()

    for tile in tiles:
        if only_discounted and not _has_discount(
            tile.get("current_price"), tile.get("previous_price")
        ):
            continue

        offer = _parse_tile(
            tile,
            supermarket_slug=supermarket_slug,
            store_region_key=store_region_key,
            category_path=category_path,
            base_url=base_url,
        )
        if offer is None:
            continue

        key = offer.external_id or offer.name
        if key in seen:
            continue
        seen.add(key)
        offers.append(offer)

    return offers
