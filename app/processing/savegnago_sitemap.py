"""Pure Savegnago sitemap XML parsing, slug matching, and PDP metadata extraction."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlparse

from app.processing.catalog_enrichment import (
    _VARIANT_GUARD_TOKENS,
    _clean_match_tokens,
    _measures_compatible,
    _resolve_normalized_measure,
    extract_brand_tokens,
    is_multi_variant_offer,
)
from app.processing.measures import BaseUnit, extract_linear_dimensions_cm
from app.processing.normalizer import normalize_ean

_LD_JSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_STATE_ASSIGN_RE = re.compile(r"(?:window\.)?__STATE__\s*=\s*\{")
_NUMBER_TOKEN_RE = re.compile(r"\d+")

SitemapMatchStatus = Literal["matched", "ambiguous", "not_found"]


@dataclass(frozen=True)
class SitemapEntry:
    """Pre-tokenized Savegnago product sitemap URL."""

    url: str
    slug: str
    tokens: frozenset[str]
    guard_tokens: frozenset[str]
    numbers: frozenset[str]
    measure: tuple[BaseUnit, Decimal] | None
    linear_dims: tuple[Decimal, ...] = ()


@dataclass(frozen=True)
class SitemapMatchResult:
    """Result of matching a catalog product against Savegnago sitemap entries."""

    status: SitemapMatchStatus
    entry: SitemapEntry | None = None
    score: float = 0.0


@dataclass(frozen=True)
class PdpValidationResult:
    """Outcome of validating fetched PDP metadata against a local product row."""

    is_valid: bool
    reason: str | None = None
    """Structured product metadata extracted from a Savegnago `/p` HTML page."""

@dataclass(frozen=True)
class PdpMetadata:
    """Structured product metadata extracted from a Savegnago `/p` HTML page."""

    product_url: str
    external_id: str | None
    sku_id: str | None
    ean: str | None
    name: str
    brand: str | None
    unit: str
    image_url: str | None
    category_path: str | None


def _clean_text(value: object) -> str | None:
    """Return a trimmed non-empty string, or None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _local_tag(tag: str) -> str:
    """Strip an XML namespace prefix from an ElementTree tag."""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def parse_sitemap_index(xml_text: str) -> list[str]:
    """Extract product sitemap URLs from a Savegnago `sitemap.xml` index."""
    if not xml_text.strip():
        return []
    root = ET.fromstring(xml_text)
    urls: list[str] = []
    seen: set[str] = set()
    for elem in root.iter():
        if _local_tag(elem.tag) != "loc":
            continue
        loc = _clean_text(elem.text)
        if loc is None or "product-" not in loc.lower():
            continue
        if loc not in seen:
            seen.add(loc)
            urls.append(loc)
    return urls


def parse_product_sitemap(xml_text: str) -> list[str]:
    """Extract canonical product `/p` URLs from a Savegnago product sitemap XML."""
    if not xml_text.strip():
        return []
    root = ET.fromstring(xml_text)
    urls: list[str] = []
    seen: set[str] = set()
    for elem in root.iter():
        if _local_tag(elem.tag) != "loc":
            continue
        loc = _clean_text(elem.text)
        if loc is None:
            continue
        path = urlparse(loc).path.rstrip("/")
        if not path.endswith("/p"):
            continue
        if loc not in seen:
            seen.add(loc)
            urls.append(loc)
    return urls


def _slug_from_pdp_url(url: str) -> str:
    """Extract the product slug from a `/<slug>/p` URL."""
    path = urlparse(url).path.strip("/")
    if path.endswith("/p"):
        path = path[:-2]
    if "/" in path:
        path = path.rsplit("/", 1)[-1]
    return path.strip("/")


def build_sitemap_index(urls: Sequence[str]) -> list[SitemapEntry]:
    """Build pre-tokenized `SitemapEntry` records from product `/p` URLs."""
    entries: list[SitemapEntry] = []
    seen_urls: set[str] = set()
    for raw_url in urls:
        url = raw_url.strip()
        if not url or url in seen_urls:
            continue
        slug = _slug_from_pdp_url(url)
        if not slug:
            continue
        seen_urls.add(url)
        slug_text = slug.replace("-", " ")
        tokens = frozenset(_clean_match_tokens(slug_text))
        guard_tokens = frozenset(tokens & _VARIANT_GUARD_TOKENS)
        numbers = frozenset(_NUMBER_TOKEN_RE.findall(slug_text))
        measure = _resolve_normalized_measure(slug_text, None)
        linear_dims = extract_linear_dimensions_cm(slug_text)
        entries.append(
            SitemapEntry(
                url=url,
                slug=slug,
                tokens=tokens,
                guard_tokens=guard_tokens,
                numbers=numbers,
                measure=measure,
                linear_dims=linear_dims,
            )
        )
    return entries


def match_product_to_sitemap(
    *,
    name: str,
    brand: str | None,
    unit: str,
    base_unit: BaseUnit | None,
    base_quantity: Decimal | None,
    entries: Sequence[SitemapEntry],
) -> SitemapMatchResult:
    """Conservatively match one active product against pre-indexed sitemap slugs."""
    if is_multi_variant_offer(name, unit, brand):
        return SitemapMatchResult(status="not_found")

    target_tokens = _clean_match_tokens(name, brand)
    brand_tokens = extract_brand_tokens(brand, supermarket_slug="savegnago")
    target_measure = _resolve_normalized_measure(name, unit, base_unit, base_quantity)
    min_tokens = 1 if (target_measure is not None and brand_tokens) else 2
    if len(target_tokens) < min_tokens:
        return SitemapMatchResult(status="not_found")

    target_guards = target_tokens & _VARIANT_GUARD_TOKENS
    target_numbers = set(_NUMBER_TOKEN_RE.findall(f"{name} {unit}"))
    target_linear_dims = extract_linear_dimensions_cm(f"{name} {unit}")

    scored: list[tuple[float, SitemapEntry]] = []
    for entry in entries:
        if not entry.tokens:
            continue
        if brand_tokens and not brand_tokens.issubset(entry.tokens):
            continue
        if target_guards != entry.guard_tokens:
            continue
        if (
            target_measure is not None
            and entry.measure is not None
            and not _measures_compatible(target_measure, entry.measure)
        ):
            continue
        if target_linear_dims and entry.linear_dims and target_linear_dims != entry.linear_dims:
            continue

        overlap = len(target_tokens & entry.tokens)
        min_overlap = 1 if len(target_tokens) == 1 else 2
        if overlap < min_overlap:
            continue
        coverage = overlap / len(target_tokens)
        if len(target_tokens) == 2 and overlap < 2:
            continue
        if coverage < 0.60:
            continue

        jaccard = overlap / len(target_tokens | entry.tokens)
        if jaccard < 0.45:
            continue

        score = jaccard
        if target_measure is not None and entry.measure is not None:
            score += 0.15
        elif target_measure is not None or entry.measure is not None:
            score -= 0.05

        if target_numbers and (target_numbers & entry.numbers):
            score += 0.05

        scored.append((score, entry))

    if not scored:
        return SitemapMatchResult(status="not_found")

    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_entry = scored[0]
    if len(scored) > 1 and (best_score - scored[1][0]) < 0.03:
        return SitemapMatchResult(status="ambiguous", score=best_score)

    return SitemapMatchResult(status="matched", entry=best_entry, score=best_score)


def validate_pdp_against_product(
    *,
    product_name: str,
    product_brand: str | None,
    product_unit: str,
    product_base_unit: BaseUnit | None,
    product_base_quantity: Decimal | None,
    pdp: PdpMetadata,
    supermarket_slug: str = "savegnago",
) -> PdpValidationResult:
    """Validate fetched PDP metadata against a local product before applying it."""
    if is_multi_variant_offer(product_name, product_unit, product_brand):
        return PdpValidationResult(is_valid=False, reason="multi_variant_offer")

    if pdp.ean is not None and normalize_ean(pdp.ean) is None:
        return PdpValidationResult(is_valid=False, reason="invalid_ean")

    target_brand_tokens = extract_brand_tokens(
        product_brand, supermarket_slug=supermarket_slug
    )
    pdp_tokens = _clean_match_tokens(pdp.name, pdp.brand)
    if target_brand_tokens and not target_brand_tokens.issubset(pdp_tokens):
        return PdpValidationResult(
            is_valid=False,
            reason=f"brand_mismatch:{sorted(target_brand_tokens)}",
        )

    target_tokens = _clean_match_tokens(product_name, product_brand)
    target_guards = target_tokens & _VARIANT_GUARD_TOKENS
    pdp_guards = pdp_tokens & _VARIANT_GUARD_TOKENS
    if target_guards != pdp_guards:
        return PdpValidationResult(
            is_valid=False,
            reason=f"variant_guard_mismatch:{sorted(target_guards)}!={sorted(pdp_guards)}",
        )

    target_measure = _resolve_normalized_measure(
        product_name,
        product_unit,
        product_base_unit,
        product_base_quantity,
    )
    pdp_measure = _resolve_normalized_measure(pdp.name, pdp.unit)
    if (
        target_measure is not None
        and pdp_measure is not None
        and not _measures_compatible(target_measure, pdp_measure)
    ):
        return PdpValidationResult(
            is_valid=False,
            reason=f"measure_mismatch:{target_measure}!={pdp_measure}",
        )

    target_dims = extract_linear_dimensions_cm(f"{product_name} {product_unit}")
    pdp_dims = extract_linear_dimensions_cm(f"{pdp.name} {pdp.unit}")
    if target_dims and pdp_dims and target_dims != pdp_dims:
        return PdpValidationResult(
            is_valid=False,
            reason=f"linear_dimension_mismatch:{target_dims}!={pdp_dims}",
        )

    if not target_tokens or not pdp_tokens:
        return PdpValidationResult(is_valid=False, reason="empty_tokens")

    overlap = len(target_tokens & pdp_tokens)
    coverage = overlap / len(target_tokens)
    if coverage < 0.60:
        return PdpValidationResult(
            is_valid=False,
            reason=f"low_token_coverage:{coverage:.2f}",
        )

    jaccard = overlap / len(target_tokens | pdp_tokens)
    if jaccard < 0.45:
        return PdpValidationResult(
            is_valid=False,
            reason=f"low_token_jaccard:{jaccard:.2f}",
        )

    if (
        jaccard <= 0.50
        and bool(target_tokens - pdp_tokens)
        and len(pdp_tokens - target_tokens) >= 2
    ):
        return PdpValidationResult(
            is_valid=False,
            reason=f"divergent_model_tokens:{jaccard:.2f}",
        )

    return PdpValidationResult(is_valid=True)


def _extract_state_json(html: str) -> dict[str, Any]:
    """Extract the `window.__STATE__` JSON object from VTEX SSR HTML when present."""
    match = _STATE_ASSIGN_RE.search(html)
    if match is None:
        return {}
    start = match.end() - 1
    decoder = json.JSONDecoder()
    try:
        parsed, _ = decoder.raw_decode(html, start)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _extract_json_ld_product(html: str) -> dict[str, Any]:
    """Extract the first `@type == 'Product'` JSON-LD block from HTML."""
    for raw_block in _LD_JSON_RE.findall(html):
        text = raw_block.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            continue
        candidates = payload if isinstance(payload, list) else [payload]
        for item in candidates:
            if isinstance(item, dict) and item.get("@type") == "Product":
                return item
    return {}


def _parse_state_fields(state: dict[str, Any]) -> dict[str, str | None]:
    """Extract product metadata fields from VTEX Apollo `window.__STATE__`."""
    external_id: str | None = None
    sku_id: str | None = None
    ean: str | None = None
    name: str | None = None
    brand: str | None = None
    unit: str | None = None
    image_url: str | None = None
    category_path: str | None = None

    for key, value in state.items():
        if not isinstance(value, dict):
            continue
        if key.startswith("Product:") and value.get("productName"):
            external_id = _clean_text(value.get("productId"))
            name = _clean_text(value.get("productName"))
            brand = _clean_text(value.get("brand"))
            categories = value.get("categories")
            if isinstance(categories, dict) and isinstance(categories.get("json"), list):
                cat_list = [c for c in categories["json"] if isinstance(c, str) and c.strip()]
                if cat_list:
                    category_path = cat_list[0].strip()
        elif key.endswith(".items.0") and (
            value.get("itemId") is not None or value.get("ean") is not None
        ):
            sku_id = _clean_text(value.get("itemId"))
            ean = normalize_ean(_clean_text(value.get("ean")))
            unit = _clean_text(value.get("measurementUnit"))
        elif image_url is None and key.startswith("Image:") and value.get("imageUrl"):
            image_url = _clean_text(value.get("imageUrl"))

    return {
        "external_id": external_id,
        "sku_id": sku_id,
        "ean": ean,
        "name": name,
        "brand": brand,
        "unit": unit,
        "image_url": image_url,
        "category_path": category_path,
    }


def parse_pdp_html(html: str, product_url: str) -> PdpMetadata | None:
    """Parse product metadata from a Savegnago `/p` HTML page."""
    state_fields = _parse_state_fields(_extract_state_json(html))
    ld = _extract_json_ld_product(html)

    ld_brand_obj = ld.get("brand")
    ld_brand = (
        _clean_text(ld_brand_obj.get("name"))
        if isinstance(ld_brand_obj, dict)
        else _clean_text(ld_brand_obj)
    )
    ld_image_raw = ld.get("image")
    ld_image = (
        _clean_text(ld_image_raw[0])
        if isinstance(ld_image_raw, list) and ld_image_raw
        else _clean_text(ld_image_raw)
    )
    ld_ean = (
        normalize_ean(_clean_text(ld.get("gtin13")))
        or normalize_ean(_clean_text(ld.get("gtin")))
        or normalize_ean(_clean_text(ld.get("gtin14")))
        or normalize_ean(_clean_text(ld.get("gtin8")))
    )
    ld_sku = _clean_text(ld.get("sku"))
    if ld_sku is not None and ld_sku.isdigit():
        ld_sku = str(int(ld_sku))

    name = state_fields["name"] or _clean_text(ld.get("name"))
    if name is None:
        return None

    return PdpMetadata(
        product_url=product_url,
        external_id=state_fields["external_id"],
        sku_id=state_fields["sku_id"] or ld_sku,
        ean=state_fields["ean"] or ld_ean,
        name=name,
        brand=state_fields["brand"] or ld_brand,
        unit=state_fields["unit"] or "un",
        image_url=state_fields["image_url"] or ld_image,
        category_path=state_fields["category_path"],
    )
