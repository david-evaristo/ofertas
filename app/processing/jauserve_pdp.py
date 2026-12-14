"""Pure Jaú Serve product detail page (PDP) metadata extraction."""

from __future__ import annotations

import re
from html import unescape

from app.processing.normalizer import normalize_ean
from app.processing.savegnago_sitemap import PdpMetadata

_PDP_MAIN_RE = re.compile(r'id="pdpMain"\s+data-pid="([^"]+)"')
_PRODUCT_NAME_RE = re.compile(
    r'<h1[^>]*class="[^"]*product-name[^"]*"[^>]*>(.*?)</h1>',
    re.DOTALL,
)
_BRAND_RE = re.compile(
    r'<div class="product-infos">\s*<a[^>]*[?&]brand=[^"]*"[^>]*>(.*?)</a>',
    re.DOTALL,
)
_EAN_RE = re.compile(r'class="product-id"[^>]*>\s*EAN:\s*([0-9]+)', re.IGNORECASE)
_IMAGE_TAG_RE = re.compile(r'<img[^>]*class="[^"]*slide-img[^"]*"[^>]*>', re.DOTALL)
_SRC_RE = re.compile(r'src="([^"]+)"')
_BREADCRUMB_ITEM_RE = re.compile(
    r'class="breadcrumb-item"[^>]*>\s*<a[^>]*>(.*?)</a>',
    re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def _clean(value: str | None) -> str | None:
    """Decode entities, strip markup, and collapse whitespace into a trimmed string."""
    if value is None:
        return None
    text = unescape(_TAG_RE.sub(" ", value))
    collapsed = _WHITESPACE_RE.sub(" ", text).strip()
    return collapsed or None


def _breadcrumb_segments(html: str) -> list[str]:
    """Return the category breadcrumb without the duplicated mobile/desktop block."""
    segments: list[str] = []
    for raw in _BREADCRUMB_ITEM_RE.findall(html):
        cleaned = _clean(raw)
        if cleaned is not None:
            segments.append(cleaned)
    if not segments:
        return []
    half = len(segments) // 2
    if len(segments) % 2 == 0 and segments[:half] == segments[half:]:
        return segments[:half]
    unique: list[str] = []
    for segment in segments:
        if segment not in unique:
            unique.append(segment)
    return unique


def parse_jauserve_pdp_html(html: str, product_url: str) -> PdpMetadata | None:
    """Parse product metadata from a Jaú Serve `/{pid}.html` product page."""
    pid_match = _PDP_MAIN_RE.search(html)
    if pid_match is None:
        return None

    name_match = _PRODUCT_NAME_RE.search(html)
    name = _clean(name_match.group(1)) if name_match else None
    if name is None:
        return None

    brand_match = _BRAND_RE.search(html)
    brand = _clean(brand_match.group(1)) if brand_match else None

    ean: str | None = None
    ean_match = _EAN_RE.search(html)
    if ean_match is not None:
        ean = normalize_ean(ean_match.group(1))

    image_url: str | None = None
    image_tag = _IMAGE_TAG_RE.search(html)
    if image_tag is not None:
        src_match = _SRC_RE.search(image_tag.group(0))
        if src_match is not None:
            image_url = src_match.group(1).strip() or None

    segments = _breadcrumb_segments(html)
    category_path = "/".join(segments) if segments else None

    return PdpMetadata(
        product_url=product_url,
        external_id=pid_match.group(1).strip() or None,
        sku_id=None,
        ean=ean,
        name=name,
        brand=brand,
        unit="un",
        image_url=image_url,
        category_path=category_path,
    )
