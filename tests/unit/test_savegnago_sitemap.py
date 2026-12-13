"""Unit tests for Savegnago sitemap XML parsing, slug matching, and PDP HTML parsing."""

from decimal import Decimal
from pathlib import Path

from app.processing.savegnago_sitemap import (
    build_sitemap_index,
    match_product_to_sitemap,
    parse_pdp_html,
    parse_product_sitemap,
    parse_sitemap_index,
)

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def test_parse_sitemap_index_extracts_only_product_sitemaps() -> None:
    """Only `product-*.xml` sitemap URLs should be returned from the index."""
    xml_text = (FIXTURES_DIR / "savegnago_sitemap_index.xml").read_text(encoding="utf-8")
    urls = parse_sitemap_index(xml_text)
    assert urls == [
        "https://www.savegnago.com.br/sitemap/product-0.xml",
        "https://www.savegnago.com.br/sitemap/product-1.xml",
    ]


def test_parse_product_sitemap_extracts_only_pdp_urls() -> None:
    """Only canonical `/p` product URLs should be returned from a product sitemap."""
    xml_text = (FIXTURES_DIR / "savegnago_product_sitemap.xml").read_text(encoding="utf-8")
    urls = parse_product_sitemap(xml_text)
    assert urls == [
        "https://www.savegnago.com.br/toalha-papel-cameratta-com-2-55-folhas/p",
        "https://www.savegnago.com.br/guardanapo-papel-cameratta-com-50-30x295/p",
        "https://www.savegnago.com.br/leite-uht-jussara-1l-integral/p",
        "https://www.savegnago.com.br/leite-uht-jussara-1l-desnatado/p",
    ]


def test_match_product_to_sitemap_resolves_cameratta_paper_towel() -> None:
    """Flyer title for Cameratta paper towel should match the exact sitemap slug."""
    xml_text = (FIXTURES_DIR / "savegnago_product_sitemap.xml").read_text(encoding="utf-8")
    entries = build_sitemap_index(parse_product_sitemap(xml_text))

    result = match_product_to_sitemap(
        name="Toalha de papel Cameratta 55 folhas com 2 rolos",
        brand="Cameratta",
        unit="un",
        base_unit="un",
        base_quantity=Decimal("2"),
        entries=entries,
    )
    assert result.status == "matched"
    assert result.entry is not None
    assert (
        result.entry.url
        == "https://www.savegnago.com.br/toalha-papel-cameratta-com-2-55-folhas/p"
    )


def test_match_product_to_sitemap_rejects_variant_and_measure_mismatches() -> None:
    """Variant guards and normalized measures must prevent wrong SKU matches."""
    entries = build_sitemap_index(
        [
            "https://www.savegnago.com.br/leite-uht-jussara-1l-integral/p",
            "https://www.savegnago.com.br/arroz-camil-tipo-1-5kg/p",
        ]
    )

    variant_mismatch = match_product_to_sitemap(
        name="Leite UHT Jussara Desnatado 1L",
        brand="Jussara",
        unit="1L",
        base_unit="l",
        base_quantity=Decimal("1"),
        entries=entries,
    )
    assert variant_mismatch.status == "not_found"

    measure_mismatch = match_product_to_sitemap(
        name="Arroz Camil Tipo 1 1kg",
        brand="Camil",
        unit="1kg",
        base_unit="kg",
        base_quantity=Decimal("1"),
        entries=entries,
    )
    assert measure_mismatch.status == "not_found"


def test_match_product_to_sitemap_marks_near_ties_as_ambiguous() -> None:
    """Close slug ties above threshold must return `ambiguous` instead of guessing."""
    entries = build_sitemap_index(
        [
            "https://www.savegnago.com.br/refrigerante-guarana-antarctica-lata-350ml/p",
            "https://www.savegnago.com.br/refrigerante-guarana-antarctica-350ml/p",
        ]
    )

    result = match_product_to_sitemap(
        name="Refrigerante Guarana Antarctica 350ml",
        brand="Antarctica",
        unit="350ml",
        base_unit="l",
        base_quantity=Decimal("0.35"),
        entries=entries,
    )
    assert result.status == "ambiguous"
    assert result.entry is None


def test_parse_pdp_html_extracts_state_and_json_ld_fallback() -> None:
    """PDP parser should extract metadata from `__STATE__` and fall back to JSON-LD."""
    html = (FIXTURES_DIR / "savegnago_pdp.html").read_text(encoding="utf-8")
    url = "https://www.savegnago.com.br/toalha-papel-cameratta-com-2-55-folhas/p"

    parsed = parse_pdp_html(html, url)
    assert parsed is not None
    assert parsed.product_url == url
    assert parsed.external_id == "87574"
    assert parsed.sku_id == "8181"
    assert parsed.ean == "7896104995594"
    assert parsed.brand == "CAMERATTA"
    assert parsed.unit == "un"
    assert (
        parsed.image_url
        == "https://savegnagoio.vtexassets.com/arquivos/ids/360817/ToalhaPapelCamerattaCom255Folhas.jpg"
    )
    assert parsed.category_path == "/Bazar E Utilidades/Descartaveis/Papel Toalha E Guardanapo/"

    json_ld_only = """
    <html><head><script type="application/ld+json">
    {"@type":"Product","name":"Sugar Test 1kg","brand":{"name":"BrandA"},"gtin13":"7891234567895","sku":"0042","image":"https://img.example/a.jpg"}
    </script></head><body></body></html>
    """
    fallback = parse_pdp_html(json_ld_only, "https://www.savegnago.com.br/sugar-test-1kg/p")
    assert fallback is not None
    assert fallback.external_id is None
    assert fallback.sku_id == "42"
    assert fallback.ean == "7891234567895"
    assert fallback.brand == "BrandA"
    assert fallback.image_url == "https://img.example/a.jpg"


def test_parse_pdp_html_supports_bare_state_without_window_prefix() -> None:
    """VTEX SSR HTML often emits `__STATE__ = {...}` without `window.`."""
    bare_state_html = """
    <html><body><script>
    __STATE__ = {
      "Product:sample-item": {
        "productId": "123",
        "productName": "Sample Item 1kg",
        "brand": "BrandX"
      },
      "Product:sample-item.items.0": {
        "itemId": "456",
        "ean": "7896104995594",
        "measurementUnit": "kg"
      },
      "Image:789": {
        "imageUrl": "https://img.example/item.jpg"
      }
    };
    </script></body></html>
    """
    parsed = parse_pdp_html(bare_state_html, "https://www.savegnago.com.br/sample-item/p")
    assert parsed is not None
    assert parsed.external_id == "123"
    assert parsed.sku_id == "456"
    assert parsed.ean == "7896104995594"
    assert parsed.unit == "kg"
    assert parsed.image_url == "https://img.example/item.jpg"
