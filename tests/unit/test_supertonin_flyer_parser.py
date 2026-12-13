"""Unit tests for Super Tonin physical flyer HTML parser and offer converter."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.collectors.supertonin.flyer_parser import (
    SupertoninFlyerListingItem,
    filter_enabled_campaigns,
    merged_items_to_raw_offers,
    parse_flyer_listing_html,
)
from app.domain.exceptions import CollectorError
from app.domain.schemas import FlyerBandExtraction, FlyerItemExtraction
from app.processing.flyer_extractor import merge_band_extractions
from app.processing.pdf_slicer import PdfBand

FIXTURE_HTML = (
    Path(__file__).resolve().parents[1] / "fixtures" / "supertonin_sao_carlos_flyers.html"
).read_text(encoding="utf-8")


def _band(page: int = 1, index: int = 0) -> PdfBand:
    """Build a minimal synthetic PDF band."""
    return PdfBand(
        page_number=page,
        band_index=index,
        image_bytes=b"\x89PNG\r\n\x1a\n",
        width=100,
        height=100,
    )


def test_parse_flyer_listing_html_handles_emkt_collisions_and_full_dates() -> None:
    """Extract unique campaign keys even when multiple flyers share `EMKT.pdf`."""
    items = parse_flyer_listing_html(
        FIXTURE_HTML,
        listing_url="https://www.luiztonin.com.br/ofertas",
    )

    assert len(items) == 4
    keys = [item.campaign_key for item in items]
    assert len(set(keys)) == 4
    assert items[0].campaign_key == "20261208-1796700001-weekly-flyer"
    assert items[0].html_valid_from == "2026-12-08"
    assert items[0].html_valid_until == "2026-12-13"
    assert (
        items[0].pdf_url
        == "https://www.luiztonin.com.br/admin/uploads/offers/20261208/1796700001_abc/SP.pdf"
    )
    assert items[1].campaign_key == "20261204-1796383074-sauce-promo-a"
    assert items[2].campaign_key == "20261203-1796314845-sauce-promo-b"
    assert items[3].pdf_url.endswith("Online%2012.12.pdf")


def test_parse_flyer_listing_html_rejects_wrong_store_page() -> None:
    """Raise `CollectorError` when the HTML does not reflect Sao Carlos."""
    other_html = "<html><body><span>Ribeirao Preto</span></body></html>"
    with pytest.raises(CollectorError, match="Sao Carlos"):
        parse_flyer_listing_html(
            other_html,
            listing_url="https://www.luiztonin.com.br/ofertas",
        )


def test_filter_enabled_campaigns_matches_key_or_title() -> None:
    """Filter discovered flyers by campaign key or title token."""
    items = parse_flyer_listing_html(
        FIXTURE_HTML,
        listing_url="https://www.luiztonin.com.br/ofertas",
    )
    filtered = filter_enabled_campaigns(items, ["weekly-flyer", "Sauce Promo B"])
    assert [item.title for item in filtered] == ["Weekly Flyer", "Sauce Promo B"]


def test_merged_items_to_raw_offers_handles_meu_tonin_and_combos() -> None:
    """Convert regular, Meu Tonin club-only, dual-price, and combo items to `RawOffer`."""
    listing = SupertoninFlyerListingItem(
        campaign_key="20261208-1796700001-weekly-flyer",
        title="Weekly Flyer",
        pdf_url="https://www.luiztonin.com.br/admin/uploads/offers/20261208/1796700001_abc/SP.pdf",
        html_valid_from="2026-12-08",
        html_valid_until="2026-12-13",
    )
    merged = merge_band_extractions(
        [
            (
                _band(),
                FlyerBandExtraction(
                    pdf_valid_from="2026-12-08",
                    pdf_valid_until="2026-12-13",
                    items=[
                        FlyerItemExtraction(
                            name="White Rice 5kg",
                            brand="Brand A",
                            unit="5kg",
                            regular_price=None,
                            club_price=24.99,
                            club_type="Meu Tonin",
                            requires_membership=True,
                        ),
                        FlyerItemExtraction(
                            name="Olive Oil 250ml",
                            brand="Brand B",
                            unit="250ml",
                            regular_price=19.99,
                            club_price=16.99,
                            club_type="meu_tonin",
                            requires_membership=False,
                        ),
                        FlyerItemExtraction(
                            name="Mixed Drink 269ml",
                            brand="Brand C",
                            unit="269ml",
                            regular_price=7.95,
                            min_quantity=6,
                            combo_unit_price=5.30,
                            combo_description="Buy 6 Pay 4",
                            limit_per_customer="8 combos per CPF",
                            notes="Provide CPF at checkout",
                        ),
                    ],
                ),
            )
        ],
        html_valid_until="2026-12-13",
        known_store_numbers=["12"],
    )

    offers = merged_items_to_raw_offers(
        merged,
        listing_item=listing,
        sao_carlos_stores=["12"],
    )
    assert len(offers) == 3
    by_name = {offer.name: offer for offer in offers}

    rice = by_name["White Rice 5kg Brand A"]
    assert rice.channel == "physical"
    assert rice.store_region_keys == ["store-12"]
    assert rice.store_scope == "all"
    assert rice.raw_current_price == Decimal("24.99")
    assert rice.raw_club_price is None
    assert rice.club_type == "meu_tonin"
    assert rice.requires_membership is True
    assert rice.valid_from == datetime(2026, 12, 8, 0, 0, 0, tzinfo=UTC)
    assert rice.valid_until == datetime(2026, 12, 13, 23, 59, 59, tzinfo=UTC)

    oil = by_name["Olive Oil 250ml Brand B"]
    assert oil.raw_current_price == Decimal("19.99")
    assert oil.raw_club_price == Decimal("16.99")
    assert oil.club_type == "meu_tonin"
    assert oil.requires_membership is False

    drink = by_name["Mixed Drink 269ml Brand C"]
    assert drink.raw_current_price == Decimal("7.95")
    assert drink.limit_per_customer == "8 combos per CPF"
    assert drink.description == "Provide CPF at checkout"
    assert "Buy 6 Pay 4 (R$ 5,30/un)" in drink.campaign_tags
    assert "33.3% a partir da 6ª unidade" in drink.campaign_tags
    assert drink.needs_review is False


def test_merged_items_to_raw_offers_discards_online_only_flyer() -> None:
    """Discard all offers when any band marks the flyer as `is_online_only`."""
    listing = SupertoninFlyerListingItem(
        campaign_key="20261212-1796999999-deals-12-12",
        title="Deals 12.12",
        pdf_url="https://www.luiztonin.com.br/admin/uploads/offers/20261212/1796999999_jkl/Online%2012.12.pdf",
        html_valid_from="2026-12-12",
        html_valid_until="2026-12-12",
    )
    merged = merge_band_extractions(
        [
            (
                _band(),
                FlyerBandExtraction(
                    is_online_only=True,
                    items=[FlyerItemExtraction(name="Sparkling Water 500ml", regular_price=2.49)],
                ),
            )
        ]
    )

    offers = merged_items_to_raw_offers(
        merged,
        listing_item=listing,
        sao_carlos_stores=["12"],
    )
    assert offers == []
