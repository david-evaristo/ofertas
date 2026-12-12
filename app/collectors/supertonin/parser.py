"""Convert VipCommerce product payloads from Super Tonin into `RawOffer` instances."""

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.domain.exceptions import ParserError
from app.domain.schemas import RawOffer
from app.processing.prices import parse_price

DEFAULT_SUPERMARKET_SLUG = "supertonin"
DEFAULT_BASE_URL = "https://www.supertonin.com.br"
DEFAULT_IMAGE_BASE_URL = (
    "https://produto-assets-vipcommerce-com-br.br-se1.magaluobjects.com/250x250"
)

_PRODUCT_KEYS = ("produtos", "products", "items", "ofertas", "results")
_PAGINATOR_KEYS = ("paginator", "pagination", "paginacao")
_NAME_KEYS = ("descricao", "nome", "name", "descricao_classificacao")
_ID_KEYS = ("classificacao_mercadologica_id", "classificacao_id", "id")
_CHILD_KEYS = (
    "filhos",
    "children",
    "subcategorias",
    "secoes",
    "classificacoes",
    "departamentos",
    "categorias",
    "classificacoes_filhas",
)


def _as_dict(value: object) -> dict[str, Any]:
    """Return the value when it is a mapping, otherwise an empty mapping."""
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:
    """Return the value when it is a list, otherwise an empty list."""
    return value if isinstance(value, list) else []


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


def _to_int(value: object) -> int | None:
    """Convert an optional numeric value into an integer."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _first_text(item: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    """Return the first non-empty text value among the candidate keys."""
    for key in keys:
        text = _text(item.get(key))
        if text is not None:
            return text
    return None


def _first_int(item: Mapping[str, Any], keys: Sequence[str]) -> int | None:
    """Return the first integer value among the candidate keys."""
    for key in keys:
        number = _to_int(item.get(key))
        if number is not None:
            return number
    return None


def extract_products(payload: object) -> list[Any]:
    """Extract the product list from a VipCommerce payload or recon wrapper."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        raise ParserError("Super Tonin payload must be a JSON object or list")

    for key in _PRODUCT_KEYS:
        products = payload.get(key)
        if isinstance(products, list):
            return products

    data = payload.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in _PRODUCT_KEYS:
            products = data.get(key)
            if isinstance(products, list):
                return products

    body = payload.get("body")
    if isinstance(body, (dict, list)):
        return extract_products(body)

    raise ParserError("Super Tonin payload has no products list")


def extract_paginator(payload: object) -> dict[str, Any]:
    """Return the paginator metadata from a VipCommerce payload when present."""
    if not isinstance(payload, dict):
        return {}

    containers: list[dict[str, Any]] = [payload]
    data = payload.get("data")
    if isinstance(data, dict):
        containers.append(data)

    for container in containers:
        for key in _PAGINATOR_KEYS:
            paginator = container.get(key)
            if isinstance(paginator, dict):
                return paginator
    return {}


def extract_total_pages(payload: object) -> int | None:
    """Return the number of pages reported by the payload, when available."""
    paginator = extract_paginator(payload)
    for key in ("total_pages", "totalPages", "last_page", "pages"):
        total_pages = _to_int(paginator.get(key))
        if total_pages is not None:
            return total_pages

    total_items = _to_int(paginator.get("total_items"))
    items_per_page = _to_int(paginator.get("items_per_page"))
    if total_items is None or not items_per_page:
        return None
    return (total_items + items_per_page - 1) // items_per_page


def build_category_paths(tree: object) -> dict[int, list[str]]:
    """Build a mapping from category id to its department/section path."""
    paths: dict[int, list[str]] = {}

    def visit(node: object, ancestors: list[str]) -> None:
        """Walk a category node recursively, carrying its ancestor names."""
        if isinstance(node, list):
            for child in node:
                visit(child, ancestors)
            return
        if not isinstance(node, dict):
            return

        name = _first_text(node, _NAME_KEYS)
        current = [*ancestors, name] if name is not None else ancestors
        node_id = _first_int(node, _ID_KEYS)
        if node_id is not None and current:
            paths.setdefault(node_id, ["/".join(current)])

        for key in (*_CHILD_KEYS, "data"):
            child = node.get(key)
            if isinstance(child, (list, dict)):
                visit(child, current)

    visit(tree, [])
    return paths


def _brand(value: object) -> str | None:
    """Extract a brand from a plain string or a nested object."""
    if isinstance(value, dict):
        return _first_text(value, ("nome", "descricao", "name"))
    return _text(value)


def _unit(value: object) -> str | None:
    """Normalize a measurement unit into lowercase text."""
    unit = _text(value)
    return unit.lower() if unit is not None else None


def _image_url(value: object) -> str | None:
    """Build the absolute product image URL from the VipCommerce asset name."""
    image = _text(value)
    if image is None:
        return None
    if image.startswith(("http://", "https://")):
        return image
    return f"{DEFAULT_IMAGE_BASE_URL}/{image.lstrip('/')}"


def _source_url(product_id: str, link: str | None, base_url: str) -> str:
    """Build the product page URL on the supermarket site."""
    url = f"{base_url.rstrip('/')}/produto/{product_id}"
    return f"{url}/{link}" if link is not None else url


def _format_percent(normal_price: Decimal, offer_price: Decimal) -> str | None:
    """Format the conditional discount percentage with at most one decimal."""
    if normal_price <= 0 or offer_price >= normal_price:
        return None

    percent = (normal_price - offer_price) / normal_price * 100
    quantized = percent.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if quantized == quantized.to_integral_value():
        return str(int(quantized))
    return format(quantized.normalize(), "f")


def _unique_tags(tags: Sequence[str]) -> list[str]:
    """Keep the first occurrence of each tag."""
    unique: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        if tag not in seen:
            seen.add(tag)
            unique.append(tag)
    return unique


def _offer_prices(
    product: Mapping[str, Any],
) -> tuple[object | None, object | None, list[str]]:
    """Resolve the current price, previous price, and campaign tags for a product."""
    normal_price = parse_price(product.get("preco"))  # type: ignore[arg-type]
    offer = _as_dict(product.get("oferta"))
    if not offer:
        return product.get("preco"), None, []

    tags: list[str] = []
    offer_name = _text(offer.get("nome"))
    if offer_name is not None:
        tags.append(offer_name)

    offer_price = parse_price(offer.get("preco_oferta"))  # type: ignore[arg-type]
    old_price = parse_price(offer.get("preco_antigo"))  # type: ignore[arg-type]
    minimum_quantity = _to_int(offer.get("quantidade_minima")) or 1

    if minimum_quantity > 1:
        current = normal_price if normal_price is not None else offer_price
        if normal_price is not None and offer_price is not None:
            percent = _format_percent(normal_price, offer_price)
            if percent is not None:
                tags.append(f"{percent}% a partir da {minimum_quantity}ª unidade")
        return current, None, _unique_tags(tags)

    current = offer_price if offer_price is not None else normal_price
    previous = None
    if old_price is not None and current is not None and old_price > current:
        previous = old_price
    return current, previous, _unique_tags(tags)


def _parse_product(
    product: object,
    *,
    supermarket_slug: str,
    store_region_key: str | None,
    category_paths: Mapping[int, Sequence[str]],
    base_url: str,
) -> RawOffer | None:
    """Convert one VipCommerce product into a `RawOffer`, or None when unusable."""
    item = _as_dict(product)
    product_id = _text(item.get("produto_id"))
    name = _text(item.get("descricao"))
    if product_id is None or name is None:
        return None

    current_price, previous_price, tags = _offer_prices(item)
    if current_price is None or parse_price(current_price) is None:  # type: ignore[arg-type]
        return None

    category_id = _to_int(item.get("classificacao_mercadologica_id"))
    category_path = list(category_paths.get(category_id, [])) if category_id else []

    return RawOffer(
        supermarket_slug=supermarket_slug,
        store_region_key=store_region_key,
        external_id=product_id,
        sku_id=_text(item.get("sku")),
        ean=_text(item.get("codigo_barras")),
        name=name,
        description=_text(item.get("observacao")),
        brand=_brand(item.get("marca")),
        unit=_unit(item.get("unidade_sigla")),
        image_url=_image_url(item.get("imagem")),
        category_path=category_path,
        raw_current_price=current_price,  # type: ignore[arg-type]
        raw_previous_price=previous_price,  # type: ignore[arg-type]
        campaign_tags=tags,
        source_url=_source_url(
            product_id,
            _text(item.get("link")),
            base_url,
        ),
    )


def parse_products(
    payload: object,
    *,
    category_paths: Mapping[int, Sequence[str]],
    store_region_key: str | None,
    base_url: str = DEFAULT_BASE_URL,
    supermarket_slug: str = DEFAULT_SUPERMARKET_SLUG,
) -> list[RawOffer]:
    """Parse a VipCommerce product payload into raw offers, deduplicating by id.

    Products without an id, name, or valid current price are skipped. The
    returned offers are not normalized yet; `app.processing.normalizer` performs
    cleanup, price conversion, and hash generation.
    """
    products = extract_products(payload)
    offers: list[RawOffer] = []
    seen: set[str] = set()

    for product in products:
        offer = _parse_product(
            product,
            supermarket_slug=supermarket_slug,
            store_region_key=store_region_key,
            category_paths=category_paths,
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
