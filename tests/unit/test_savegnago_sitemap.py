"""Unit tests for Savegnago sitemap XML parsing, slug matching, and PDP HTML parsing."""

from decimal import Decimal
from pathlib import Path

from app.processing.savegnago_sitemap import (
    PdpMetadata,
    build_sitemap_index,
    match_product_to_sitemap,
    parse_pdp_html,
    parse_product_sitemap,
    parse_sitemap_index,
    validate_pdp_against_product,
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


def test_match_product_to_sitemap_blocks_multi_variant_and_preserves_own_brand() -> None:
    """Reject multi-variant `ou` offers and keep private-label `Savegnago` matches."""
    entries = build_sitemap_index(
        [
            "https://www.savegnago.com.br/iogurte-grego-vigor-zero-90g/p",
            "https://www.savegnago.com.br/ervilha-milho-verde-predilecta-lata-170g/p",
            "https://www.savegnago.com.br/panetone-chocolate-savegnago-400g/p",
            "https://www.savegnago.com.br/frigideira-tramontina-loreto-24cm/p",
        ]
    )

    assert (
        match_product_to_sitemap(
            name="Iogurte grego Vigor tradicional ou zero 90g",
            brand="Vigor",
            unit="90g",
            base_unit="kg",
            base_quantity=Decimal("0.09"),
            entries=entries,
        ).status
        == "not_found"
    )
    assert (
        match_product_to_sitemap(
            name="Milho verde ou Ervilha Predilecta 170g",
            brand="Predilecta",
            unit="170g",
            base_unit="kg",
            base_quantity=Decimal("0.17"),
            entries=entries,
        ).status
        == "not_found"
    )
    assert (
        match_product_to_sitemap(
            name="Frigideira wok antiaderente Tramontina Loreto 28cm",
            brand="Tramontina",
            unit="un",
            base_unit="un",
            base_quantity=Decimal("1"),
            entries=entries,
        ).status
        == "not_found"
    )

    own_brand = match_product_to_sitemap(
        name="Panettone Savegnago Chocolate 400g",
        brand="Savegnago",
        unit="400g",
        base_unit="kg",
        base_quantity=Decimal("0.4"),
        entries=entries,
    )
    assert own_brand.status == "matched"
    assert own_brand.entry is not None
    assert own_brand.entry.slug == "panetone-chocolate-savegnago-400g"


def test_validate_pdp_against_product_rejects_mismatched_pdps() -> None:
    """Reject PDPs with measure, variant guard, token, or linear dimension mismatches."""
    # Kibon 1.5L vs Mini Eskibon 135ml
    res_kibon = validate_pdp_against_product(
        product_name="Sorvete Kibon",
        product_brand="Kibon",
        product_unit="1,5L",
        product_base_unit="l",
        product_base_quantity=Decimal("1.5"),
        pdp=PdpMetadata(
            product_url="https://www.savegnago.com.br/sorvete-kibon-mini-eskibon/p",
            external_id="1",
            sku_id="1",
            ean="7891000100103",
            name="Sorvete Kibon Mini Eskibon Classico 135ML",
            brand="Kibon",
            unit="un",
            image_url=None,
            category_path=None,
        ),
    )
    assert res_kibon.is_valid is False
    assert "measure_mismatch" in (res_kibon.reason or "")

    # Castanha 140g vs Nozes 95gg
    res_castanha = validate_pdp_against_product(
        product_name="Castanha do Para sem casca Raiz Bem",
        product_brand="Raiz Bem",
        product_unit="140g",
        product_base_unit="kg",
        product_base_quantity=Decimal("0.14"),
        pdp=PdpMetadata(
            product_url="https://www.savegnago.com.br/castanha-raiz-bem140g/p",
            external_id="2",
            sku_id="2",
            ean="7891000100103",
            name="Nozes Raiz Bem 95Gg Sem casca",
            brand="Raiz Bem",
            unit="un",
            image_url=None,
            category_path=None,
        ),
    )
    assert res_castanha.is_valid is False

    # Refil vs Aparelho + Refil
    res_refil = validate_pdp_against_product(
        product_name="Inseticida eletrico SBP 45 noites refil",
        product_brand="SBP",
        product_unit="un",
        product_base_unit="un",
        product_base_quantity=Decimal("1"),
        pdp=PdpMetadata(
            product_url="https://www.savegnago.com.br/repelente-sbp-45-noites/p",
            external_id="3",
            sku_id="3",
            ean="7891000100103",
            name="Repelente Eletrico Liquido SBP 45 Noites Aparelho + Refil",
            brand="SBP",
            unit="un",
            image_url=None,
            category_path=None,
        ),
    )
    assert res_refil.is_valid is False
    assert "variant_guard_mismatch" in (res_refil.reason or "")

    # 28cm vs 24cm
    res_pan = validate_pdp_against_product(
        product_name="Frigideira wok antiaderente de aluminio Tramontina Loreto 28cm",
        product_brand="Tramontina",
        product_unit="un",
        product_base_unit="un",
        product_base_quantity=Decimal("1"),
        pdp=PdpMetadata(
            product_url="https://www.savegnago.com.br/frigideira-tramontina-loreto/p",
            external_id="4",
            sku_id="4",
            ean="7891000100103",
            name="Frigideira Aluminio Tramontina Antiaderente Loreto 24cm Verm",
            brand="Tramontina",
            unit="un",
            image_url=None,
            category_path=None,
        ),
    )
    assert res_pan.is_valid is False
    assert "variant_guard_mismatch" in (res_pan.reason or "") or "linear_dimension" in (
        res_pan.reason or ""
    )
