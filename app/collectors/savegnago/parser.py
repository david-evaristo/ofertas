"""Convert Savegnago VTEX GraphQL payloads into `RawOffer` instances."""

from datetime import UTC, datetime
from typing import Any

from app.domain.exceptions import ParserError
from app.domain.schemas import RawOffer

DEFAULT_SUPERMARKET_SLUG = "savegnago"
DEFAULT_SOURCE_URL = "https://www.savegnago.com.br"


def _as_dict(value: object) -> dict[str, Any]:
    """Return the value when it is a mapping, otherwise an empty mapping."""
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:
    """Return the value when it is a list, otherwise an empty list."""
    return value if isinstance(value, list) else []


def _first(values: list[Any]) -> Any:
    """Return the first list item, or None when the list is empty."""
    return values[0] if values else None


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


def _parse_datetime(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp, ignoring placeholders and invalid values."""
    text = _text(value)
    if text is None:
        return None

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.year <= 1:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _extract_products(payload: object) -> list[Any]:
    """Extract the product list from a VTEX payload or recon response wrapper."""
    if not isinstance(payload, dict):
        raise ParserError("Savegnago payload must be a JSON object")

    body = _as_dict(payload.get("body")) or payload
    data = body.get("data")
    if not isinstance(data, dict):
        raise ParserError("Savegnago payload has no data object")

    products = data.get("products")
    if isinstance(products, list):
        return products

    product_search = data.get("productSearch")
    if isinstance(product_search, dict):
        search_products = product_search.get("products")
        if isinstance(search_products, list):
            return search_products

    raise ParserError("Savegnago payload has no products list")


def _campaign_tags(product: dict[str, Any]) -> list[str]:
    """Extract unique campaign names from VTEX product clusters."""
    tags: list[str] = []
    seen: set[str] = set()
    for cluster in _as_list(product.get("productClusters")):
        name = _text(_as_dict(cluster).get("name"))
        if name is not None and name not in seen:
            seen.add(name)
            tags.append(name)
    return tags


def _category_paths(product: dict[str, Any]) -> list[str]:
    """Extract the non-empty VTEX category paths."""
    paths: list[str] = []
    for value in _as_list(product.get("categories")):
        path = _text(value)
        if path is not None:
            paths.append(path)
    return paths


def _parse_product(
    product: object,
    *,
    supermarket_slug: str,
    store_region_key: str | None,
    source_url: str,
) -> RawOffer | None:
    """Convert one VTEX product into a `RawOffer`, or None when unusable."""
    item = _as_dict(product)
    name = _text(item.get("productName"))
    items = _as_list(item.get("items"))
    sku = _as_dict(_first(items))
    seller = _as_dict(_first(_as_list(sku.get("sellers"))))
    offer = _as_dict(seller.get("commertialOffer"))
    current_price = offer.get("Price")

    if name is None or current_price is None:
        return None

    image = _as_dict(_first(_as_list(sku.get("images"))))

    return RawOffer(
        supermarket_slug=supermarket_slug,
        store_region_key=store_region_key,
        external_id=_text(item.get("productId")),
        sku_id=_text(sku.get("itemId")),
        ean=_text(sku.get("ean")),
        name=name,
        description=_text(item.get("description")),
        brand=_text(item.get("brand")),
        unit=_text(sku.get("measurementUnit")),
        image_url=_text(image.get("imageUrl")),
        category_path=_category_paths(item),
        raw_current_price=current_price,
        raw_previous_price=offer.get("ListPrice"),
        valid_until=_parse_datetime(offer.get("PriceValidUntil")),
        campaign_tags=_campaign_tags(item),
        source_url=source_url,
    )


def parse_products(
    payload: object,
    *,
    supermarket_slug: str = DEFAULT_SUPERMARKET_SLUG,
    store_region_key: str | None = None,
    source_url: str = DEFAULT_SOURCE_URL,
) -> list[RawOffer]:
    """Parse a VTEX `Products` or `productSearchV3` payload into raw offers.

    Products without a name or price are skipped. The returned offers are not
    normalized yet; `app.processing.normalizer.normalize_offer` performs cleanup,
    price conversion, and hash generation.
    """
    products = _extract_products(payload)
    offers: list[RawOffer] = []
    for product in products:
        offer = _parse_product(
            product,
            supermarket_slug=supermarket_slug,
            store_region_key=store_region_key,
            source_url=source_url,
        )
        if offer is not None:
            offers.append(offer)
    return offers
