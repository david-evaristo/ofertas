"""Unit tests for the Jaú Serve product detail page parser."""

from pathlib import Path

from app.processing.jauserve_pdp import parse_jauserve_pdp_html

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
PRODUCT_URL = "https://www.jauserve.com.br/7891000065440.html"


def read_fixture(name: str) -> str:
    """Return the text of a fixture file from `tests/fixtures`."""
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_parse_jauserve_pdp_extracts_metadata() -> None:
    """Extract name, brand, EAN, image, and category from a product page."""
    meta = parse_jauserve_pdp_html(read_fixture("jauserve_pdp.html"), PRODUCT_URL)

    assert meta is not None
    assert meta.product_url == PRODUCT_URL
    assert meta.external_id == "7891000065440"
    assert meta.sku_id is None
    assert meta.name == "Condensed Milk Sweetened Can 395g"
    assert meta.brand == "Sweet & Milk"
    assert meta.ean == "7891000065440"
    assert meta.unit == "un"
    assert meta.image_url is not None
    assert meta.image_url.startswith(
        "https://www.jauserve.com.br/dw/image/v2/BFJL_PRD/on/demandware.static/"
    )
    assert meta.category_path == "Grocery/Baking/Condensed Milk"


def test_parse_jauserve_pdp_keeps_plu_without_ean() -> None:
    """Keep the page product id as external id but drop a non-GTIN code."""
    meta = parse_jauserve_pdp_html(
        read_fixture("jauserve_pdp_plu.html"),
        "https://www.jauserve.com.br/2813.html",
    )

    assert meta is not None
    assert meta.external_id == "2813"
    assert meta.ean is None
    assert meta.brand is None
    assert meta.name == "Fresh Banana Per Kg"
    assert meta.category_path == "Produce/Fruit"


def test_parse_jauserve_pdp_rejects_error_page() -> None:
    """Return None when the page has no product container."""
    assert (
        parse_jauserve_pdp_html(
            read_fixture("jauserve_pdp_error.html"),
            "https://www.jauserve.com.br/9999999999999.html",
        )
        is None
    )


def test_parse_jauserve_pdp_requires_product_name() -> None:
    """Return None when the product container exists but the name is missing."""
    html = '<div id="pdpMain" data-pid="7891000065440"></div>'

    assert parse_jauserve_pdp_html(html, PRODUCT_URL) is None


def test_parse_jauserve_pdp_deduplicates_breadcrumb() -> None:
    """Collapse the duplicated desktop and mobile breadcrumbs into one path."""
    html = (
        '<div id="pdpMain" data-pid="7891000065440">'
        '<h1 class="product-name">Condensed Milk Sweetened Can 395g</h1>'
        '<div class="product-breadcrumb">'
        '<li class="breadcrumb-item"><a href="/x">Grocery</a></li>'
        '<li class="breadcrumb-item"><a href="/y">Baking</a></li>'
        "</div>"
        '<div class="product-breadcrumb">'
        '<li class="breadcrumb-item"><a href="/x">Grocery</a></li>'
        '<li class="breadcrumb-item"><a href="/y">Baking</a></li>'
        "</div>"
        "</div>"
    )

    meta = parse_jauserve_pdp_html(html, PRODUCT_URL)

    assert meta is not None
    assert meta.category_path == "Grocery/Baking"
