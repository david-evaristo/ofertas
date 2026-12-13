"""Unit tests for Savegnago physical flyer listing, date, store, and club rules."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from app.collectors.savegnago.flyer_parser import (
    SavegnagoFlyerListingItem,
    extract_dates_from_pdf_text,
    filter_enabled_campaigns,
    merged_items_to_raw_offers,
    normalize_club_type,
    parse_flyer_listing_html,
    resolve_sao_carlos_stores,
)
from app.domain.schemas import FlyerBandExtraction, FlyerItemExtraction, RawOffer
from app.processing.catalog_enrichment import (
    CatalogMetadata,
    enrich_offers_from_online_catalog,
)
from app.processing.flyer_extractor import merge_band_extractions
from app.processing.normalizer import make_dedup_key
from app.processing.pdf_slicer import PdfBand

_FIXTURE_HTML = Path("tests/fixtures/savegnago_saocarlos_flyers.html")


def _band(page: int = 1, index: int = 0) -> PdfBand:
    """Create a synthetic PDF band for merge tests."""
    return PdfBand(
        page_number=page,
        band_index=index,
        image_bytes=b"\x89PNG\r\n\x1a\n",
        width=100,
        height=100,
    )


def test_parse_flyer_listing_html_preserves_percent_1f_and_titles() -> None:
    """Parse `/saocarlos` cards while preserving `%1F%1F` encoding in PDF URLs."""
    html_text = _FIXTURE_HTML.read_text(encoding="utf-8")
    items = parse_flyer_listing_html(
        html_text,
        listing_url="https://www.savegnago.com.br/saocarlos",
    )

    assert len(items) == 4
    assert [item.campaign_key for item in items] == [
        "ofertas-da-semana",
        "revista-quinzenal",
        "revista-seara",
        "revista-danone-e-scala",
    ]
    assert items[0].title == "Ofertas da Semana"
    assert items[0].html_valid_until is None
    assert (
        items[2].pdf_url
        == "https://imagens.savegnagoonline.com.br/revista%1F%1Fdigital/Revista-digital01.pdf"
    )
    assert (
        items[3].pdf_url
        == "https://imagens.savegnagoonline.com.br/revista%1F%1Fdigital/Revista-digital02.pdf"
    )


def test_filter_enabled_campaigns_matches_key_or_title() -> None:
    """Filter Savegnago flyers by configured campaign keys or titles."""
    items = parse_flyer_listing_html(
        _FIXTURE_HTML.read_text(encoding="utf-8"),
        listing_url="https://www.savegnago.com.br/saocarlos",
    )
    filtered = filter_enabled_campaigns(items, ["ofertas-da-semana"])
    assert len(filtered) == 1
    assert filtered[0].campaign_key == "ofertas-da-semana"
    assert len(filter_enabled_campaigns(items, [])) == 4


def test_extract_dates_from_pdf_text_parses_brazilian_ranges() -> None:
    """Extract start and end dates from Savegnago native PDF footer text."""
    assert extract_dates_from_pdf_text(
        "Ofertas validas de 10 a 13/12/2026 para Sao Carlos."
    ) == ("2026-12-10", "2026-12-13")
    assert extract_dates_from_pdf_text(
        "Revista Quinzenal 07/12 a 20/12/2026"
    ) == ("2026-12-07", "2026-12-20")
    assert extract_dates_from_pdf_text(
        "Valido ate 14/12/2026"
    ) == (None, "2026-12-14")


def test_resolve_sao_carlos_stores_combines_campaign_and_item_rules() -> None:
    """Intersect flyer-level and item-level store restrictions for Sao Carlos."""
    stores = ["29", "33", "35"]

    assert resolve_sao_carlos_stores([], [], store_numbers=stores) == (
        "all",
        ["store-29", "store-33", "store-35"],
    )
    assert resolve_sao_carlos_stores(
        [], [], campaign_only_stores=["29", "35"], store_numbers=stores
    ) == ("specific", ["store-29", "store-35"])
    assert resolve_sao_carlos_stores(
        ["33", "35"], [], campaign_only_stores=["29", "35"], store_numbers=stores
    ) == ("specific", ["store-35"])


def test_normalize_club_type_handles_savegnago_programs() -> None:
    """Normalize Save Ganhe and Nosso Cartao labels to canonical identifiers."""
    assert normalize_club_type("Save Ganhe") == "save_ganhe"
    assert normalize_club_type("save_ganhe") == "save_ganhe"
    assert normalize_club_type("Nosso Cartão") == "nosso_cartao"
    assert normalize_club_type("nosso_cartao") == "nosso_cartao"
    assert normalize_club_type(None) is None


def test_merged_items_to_raw_offers_handles_clubs_boxes_packs_and_stores() -> None:
    """Convert merged Savegnago items preserving club prices, box dates, packs, and stores."""
    listing = SavegnagoFlyerListingItem(
        campaign_key="ofertas-da-semana",
        title="Ofertas da Semana",
        pdf_url="https://imagens.savegnagoonline.com.br/jornal-semanal-app/Sao_Carlos.pdf",
    )
    merged = merge_band_extractions(
        [
            (
                _band(1, 0),
                FlyerBandExtraction(
                    pdf_valid_from="2026-12-10",
                    pdf_valid_until="2026-12-13",
                    items=[
                        FlyerItemExtraction(
                            name="Arroz Tipo 1 4R 5kg",
                            unit="5kg",
                            regular_price=19.90,
                            club_price=18.90,
                            club_type="Nosso Cartao",
                            limit_per_customer="6 unidades por cliente",
                            item_valid_until="2026-12-12",
                        ),
                        FlyerItemExtraction(
                            name="Stella Pure Gold Lata 350ml",
                            unit="350ml",
                            regular_price=5.99,
                            club_price=4.69,
                            club_type="Save Ganhe",
                            min_quantity=8,
                            limit_per_customer="64 unidades por CPF (levando 8 unid.)",
                        ),
                    ],
                ),
            )
        ],
        known_store_numbers=["29", "33", "35"],
    )

    offers = merged_items_to_raw_offers(
        merged,
        listing_item=listing,
        sao_carlos_stores=["29", "33", "35"],
    )
    assert len(offers) == 2

    arroz, stella = offers
    assert arroz.supermarket_slug == "savegnago"
    assert arroz.channel == "physical"
    assert arroz.raw_current_price == Decimal("19.9")
    assert arroz.raw_club_price == Decimal("18.9")
    assert arroz.club_type == "nosso_cartao"
    assert arroz.valid_until == datetime(2026, 12, 12, 23, 59, 59, tzinfo=UTC)
    assert arroz.store_scope == "all"
    assert arroz.store_region_keys == ["store-29", "store-33", "store-35"]

    assert stella.raw_current_price == Decimal("5.99")
    assert stella.raw_club_price == Decimal("4.69")
    assert stella.club_type == "save_ganhe"
    assert "Levando 8+ unid." in stella.campaign_tags
    assert stella.valid_until == datetime(2026, 12, 13, 23, 59, 59, tzinfo=UTC)


def test_merged_items_flags_missing_validity_date() -> None:
    """Flag `needs_review` when neither item, model, nor fallback PDF text gives a date."""
    listing = SavegnagoFlyerListingItem(
        campaign_key="revista-quinzenal",
        title="Revista Quinzenal",
        pdf_url="https://imagens.savegnagoonline.com.br/buckup/Revista_festivais.pdf",
    )
    merged = merge_band_extractions(
        [
            (
                _band(1, 0),
                FlyerBandExtraction(
                    campaign_only_stores=["29", "35"],
                    items=[FlyerItemExtraction(name="Cafe Caboclo 500g", regular_price=22.90)],
                ),
            )
        ],
        known_store_numbers=["29", "33", "35"],
    )
    offers = merged_items_to_raw_offers(
        merged,
        listing_item=listing,
        sao_carlos_stores=["29", "33", "35"],
    )
    assert len(offers) == 1
    assert offers[0].store_scope == "specific"
    assert offers[0].store_region_keys == ["store-29", "store-35"]
    assert offers[0].needs_review is True
    assert "missing validity date" in (offers[0].review_reason or "")


def test_enrich_offers_from_catalog_exact_canonical_and_ambiguous() -> None:
    """Enrich exact and unique canonical matches while rejecting ambiguous ones."""
    catalog = [
        CatalogMetadata(
            name="Cafe Caboclo 500g",
            brand="Caboclo",
            dedup_key=make_dedup_key("Cafe Caboclo 500g", "Caboclo", "500g"),
            ean="7891000100103",
            image_url="https://savegnago.vteximg.com.br/cafe.jpg",
        ),
        CatalogMetadata(
            name="Arroz Tipo 1 4R Pacote 5kg",
            brand="4R",
            dedup_key=make_dedup_key("Arroz Tipo 1 4R Pacote 5kg", "4R", "un"),
            ean="7896000200205",
            image_url="https://savegnago.vteximg.com.br/arroz.jpg",
        ),
        CatalogMetadata(
            name="Iogurte Grego Danone Morango 90g",
            brand="Danone",
            dedup_key=make_dedup_key("Iogurte Grego Danone Morango 90g", "Danone", "un"),
            ean="7891025100011",
            image_url="https://savegnago.vteximg.com.br/danone-morango.jpg",
        ),
        CatalogMetadata(
            name="Iogurte Grego Danone Tradicional 90g",
            brand="Danone",
            dedup_key=make_dedup_key("Iogurte Grego Danone Tradicional 90g", "Danone", "un"),
            ean="7891025100028",
            image_url="https://savegnago.vteximg.com.br/danone-tradicional.jpg",
        ),
    ]

    offers = [
        # Exact dedup_key match
        RawOffer(
            supermarket_slug="savegnago",
            channel="physical",
            name="Cafe Caboclo 500g",
            brand="Caboclo",
            unit="500g",
            raw_current_price=Decimal("22.90"),
            raw_club_price=Decimal("19.90"),
            source_url="https://imagens.savegnagoonline.com.br/Sao_Carlos.pdf",
        ),
        # Unique canonical match (tokens + measure)
        RawOffer(
            supermarket_slug="savegnago",
            channel="physical",
            name="Arroz Tipo 1 4R 5kg",
            brand="4R",
            unit="5kg",
            raw_current_price=Decimal("19.90"),
            source_url="https://imagens.savegnagoonline.com.br/Sao_Carlos.pdf",
        ),
        # Ambiguous match (2 flavors match "Iogurte Grego Danone 90g") -> not enriched
        RawOffer(
            supermarket_slug="savegnago",
            channel="physical",
            name="Iogurte Grego Danone 90g",
            brand="Danone",
            unit="90g",
            raw_current_price=Decimal("4.99"),
            source_url="https://imagens.savegnagoonline.com.br/Revista-digital02.pdf",
        ),
    ]

    enriched = enrich_offers_from_online_catalog(offers, catalog)
    assert len(enriched) == 3

    assert enriched[0].ean == "7891000100103"
    assert enriched[0].image_url == "https://savegnago.vteximg.com.br/cafe.jpg"
    assert enriched[0].raw_current_price == Decimal("22.90")
    assert enriched[0].raw_club_price == Decimal("19.90")
    assert enriched[0].channel == "physical"

    assert enriched[1].ean == "7896000200205"
    assert enriched[1].image_url == "https://savegnago.vteximg.com.br/arroz.jpg"

    assert enriched[2].ean is None
    assert enriched[2].image_url is None
