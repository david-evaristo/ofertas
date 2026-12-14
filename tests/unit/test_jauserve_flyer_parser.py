"""Unit tests for the Jaú Serve physical flyer HTML parser and PDF storage."""

import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.collectors.jauserve.flyer_parser import (
    FlyerListingItem,
    cleanup_expired_flyers,
    extract_valid_until_from_text,
    filter_enabled_campaigns,
    merged_items_to_raw_offers,
    parse_flyer_listing_html,
    resolve_sao_carlos_stores,
    save_flyer_pdf,
)
from app.domain.schemas import FlyerBandExtraction, FlyerItemExtraction
from app.processing.flyer_extractor import merge_band_extractions
from app.processing.normalizer import normalize_offer
from app.processing.pdf_slicer import PdfBand

LISTING_URL = "https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/"

SAMPLE_LISTING_HTML = """
<div class="tabloid-grid">
  <article class="tabloid-card">
    <h3>Ofertas Final de Semana</h3>
    <p>Valido de 11/12/2026 ate 13/12/2026</p>
    <a href="/wp-content/uploads/2026/12/jau_serve_weekend_11_a_13.pdf">Baixar</a>
  </article>
  <article class="tabloid-card">
    <h3>Exclusivas JS Card</h3>
    <p>Ofertas validas ate 20/12</p>
    <a href="https://jauservesupermercados.com.br/wp-content/uploads/2026/12/js_card.pdf?v=2">
      Ver Tabloide
    </a>
  </article>
  <article class="tabloid-card">
    <h3>Ofertas Final de Semana</h3>
    <a href="/wp-content/uploads/2026/12/jau_serve_weekend_11_a_13.pdf">Duplicate link</a>
  </article>
</div>
"""


def test_parse_flyer_listing_html_extracts_unique_campaigns_and_dates() -> None:
    """Parse unique flyer PDF links, titles, and expiration dates from HTML."""
    items = parse_flyer_listing_html(
        SAMPLE_LISTING_HTML,
        listing_url=LISTING_URL,
        reference_year=2026,
    )

    assert len(items) == 2
    assert items[0].title == "Ofertas Final de Semana"
    assert items[0].campaign_key == "jau-serve-weekend-11-a-13"
    assert (
        items[0].pdf_url
        == "https://jauservesupermercados.com.br/wp-content/uploads/2026/12/jau_serve_weekend_11_a_13.pdf"
    )
    assert items[0].html_valid_until == "2026-12-13"

    assert items[1].title == "Exclusivas JS Card"
    assert items[1].campaign_key == "js-card"
    assert items[1].html_valid_until == "2026-12-20"


def test_extract_valid_until_handles_invalid_and_missing_dates() -> None:
    """Return None when dates are missing or invalid."""
    assert extract_valid_until_from_text("No date here") is None
    assert extract_valid_until_from_text("Valido ate 31/02/2026") is None
    assert extract_valid_until_from_text("De 10/12 a 15/12/2026") == "2026-12-15"


def test_save_flyer_pdf_and_cleanup_expired(tmp_path: Path) -> None:
    """Save PDFs by SHA-256 idempotently and clean up expired files."""
    payload = b"%PDF-1.4\nfake pdf bytes"
    sha256, path1, size = save_flyer_pdf(payload, tmp_path, supermarket_slug="jauserve")
    sha256_again, path2, size_again = save_flyer_pdf(
        payload, tmp_path, supermarket_slug="jauserve"
    )

    assert sha256 == sha256_again
    assert path1 == path2
    assert path1.exists()
    assert path1.name == f"{sha256}.pdf"
    assert size == size_again == len(payload)

    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    old_ts = (now - timedelta(days=45)).timestamp()
    os.utime(path1, (old_ts, old_ts))

    removed = cleanup_expired_flyers(
        tmp_path, retention_days=30, supermarket_slug="jauserve", now=now
    )
    assert removed == 1
    assert not path1.exists()


def test_resolve_sao_carlos_stores_handles_only_and_exclude_badges() -> None:
    """Resolve only_stores, exclude_stores, and all-store scopes for Sao Carlos."""
    stores = ["06", "07", "09", "10", "13", "18", "22", "32"]

    assert resolve_sao_carlos_stores([], [], store_numbers=stores) == (
        "all",
        [f"store-{n}" for n in stores],
    )
    assert resolve_sao_carlos_stores(["10", "22", "32"], [], store_numbers=stores) == (
        "specific",
        ["store-10", "store-22", "store-32"],
    )
    assert resolve_sao_carlos_stores([], ["02", "07", "20"], store_numbers=stores) == (
        "specific",
        ["store-06", "store-09", "store-10", "store-13", "store-18", "22", "32"][:5]
        + ["store-22", "store-32"],
    )
    # Offer restricted to non-Sao-Carlos stores yields empty list
    assert resolve_sao_carlos_stores(["01", "02"], [], store_numbers=stores) == (
        "specific",
        [],
    )


def test_filter_enabled_campaigns_matches_key_or_title() -> None:
    """Filter flyers by campaign key or title substring when configured."""
    items = [
        FlyerListingItem(campaign_key="weekend", title="Ofertas Final de Semana", pdf_url="https://x/1.pdf"),
        FlyerListingItem(campaign_key="js-card", title="Exclusivas JS Card", pdf_url="https://x/2.pdf"),
        FlyerListingItem(campaign_key="padaria", title="Padaria", pdf_url="https://x/3.pdf"),
    ]
    assert len(filter_enabled_campaigns(items, [])) == 3
    filtered = filter_enabled_campaigns(items, ["weekend", "JS Card"])
    assert [i.campaign_key for i in filtered] == ["weekend", "js-card"]


def test_ground_truth_133_items_evaluation() -> None:
    """Evaluate extraction merge, store scoping, and normalization against the 133-item fixture."""
    fixture_path = (
        Path(__file__).resolve().parents[2]
        / "data"
        / "supermarkets"
        / "jauserve"
        / "tabloide_physical_before.json"
    )
    if not fixture_path.exists():
        return

    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    gt_items = payload["items"]
    assert len(gt_items) == 133

    sao_carlos_stores = [s["store_number"] for s in payload["sao_carlos_stores"]]
    band_items: list[FlyerItemExtraction] = []
    for raw_item in gt_items:
        band_items.append(
            FlyerItemExtraction(
                name=raw_item["name"],
                brand=raw_item["brand"],
                unit=raw_item["unit"],
                category=raw_item["section"],
                regular_price=float(raw_item["regular_price"]),
                club_price=(
                    float(raw_item["club_price"]) if raw_item["club_price"] is not None else None
                ),
                club_type=raw_item["club_type"],
                limit_per_customer=raw_item["limit_per_customer"],
                only_stores=raw_item["only_stores"],
                exclude_stores=raw_item["exclude_stores"],
                store_scope=(
                    "specific"
                    if raw_item["only_stores"] or raw_item["exclude_stores"]
                    else "all"
                ),
            )
        )

    merged = merge_band_extractions(
        [
            (
                PdfBand(page_number=1, band_index=0, image_bytes=b"", width=1, height=1),
                FlyerBandExtraction(
                    items=band_items,
                    pdf_valid_from=payload["valid_from"],
                    pdf_valid_until=payload["valid_until"],
                ),
            )
        ],
        html_valid_until=payload["valid_until"],
        known_store_numbers=sao_carlos_stores,
    )
    listing = FlyerListingItem(
        campaign_key="ofertas-final-de-semana",
        title=payload["title"],
        pdf_url=payload["pdf_url"],
        html_valid_until=payload["valid_until"],
    )
    raw_offers = merged_items_to_raw_offers(
        merged,
        listing_item=listing,
        sao_carlos_stores=sao_carlos_stores,
    )
    normalized = [normalize_offer(raw) for raw in raw_offers]

    assert len(normalized) == len(gt_items)
    for offer, gt in zip(normalized, gt_items, strict=True):
        assert offer.channel == "physical"
        assert offer.current_price == Decimal(gt["regular_price"]).quantize(Decimal("0.01"))
        if gt["club_price"] is not None:
            assert offer.club_price == Decimal(gt["club_price"]).quantize(Decimal("0.01"))
        else:
            assert offer.club_price is None


def test_jauserve_physical_fixtures_parse_cleanly() -> None:
    """Ensure the Jauserve flyer listing and band fixtures parse into valid models."""
    fixtures_dir = Path(__file__).resolve().parents[1] / "fixtures"
    listing_html = (fixtures_dir / "jauserve_flyers_listing.html").read_text(encoding="utf-8")
    listing_items = parse_flyer_listing_html(
        listing_html,
        listing_url=LISTING_URL,
        reference_year=2026,
    )
    assert len(listing_items) == 2
    assert listing_items[0].campaign_key == "tabloide-jau-serve-card-08-a-14-dezembro"
    assert listing_items[0].html_valid_until == "2026-12-14"

    band_payload = (fixtures_dir / "jauserve_flyer_band.json").read_text(encoding="utf-8")
    extraction = FlyerBandExtraction.model_validate_json(band_payload)
    assert len(extraction.items) == 3
    assert extraction.items[0].brand == "Imperio"
    assert extraction.items[2].brand is None


def test_populate_physical_coverage_telemetry_counts_sources() -> None:
    """Compute physical coverage ratios and online vs. crop image counts."""
    from app.domain.schemas import RawOffer
    from app.processing.flyer_extractor import (
        CollectionTelemetry,
        populate_physical_coverage_telemetry,
    )

    offers = [
        RawOffer(
            supermarket_slug="jauserve",
            channel="physical",
            name="Item A",
            brand="BrandA",
            unit="un",
            raw_current_price=Decimal("5.00"),
            ean="7891000100103",
            image_url="https://cdn.example.com/a.jpg",
            source_url="https://example.com/flyer.pdf",
        ),
        RawOffer(
            supermarket_slug="jauserve",
            channel="physical",
            name="Item B",
            brand="BrandB",
            unit="un",
            raw_current_price=Decimal("6.00"),
            image_url="/api/media/jauserve/abc_1_0_1.jpg",
            source_url="https://example.com/flyer.pdf",
        ),
        RawOffer(
            supermarket_slug="jauserve",
            channel="physical",
            name="Item C",
            brand=None,
            unit="un",
            raw_current_price=Decimal("7.00"),
            source_url="https://example.com/flyer.pdf",
        ),
        RawOffer(
            supermarket_slug="jauserve",
            channel="physical",
            name="Item D",
            brand="BrandD",
            unit="un",
            raw_current_price=Decimal("8.00"),
            source_url="https://example.com/flyer.pdf",
        ),
    ]
    telemetry = CollectionTelemetry()
    populate_physical_coverage_telemetry(telemetry, offers)

    assert telemetry.physical_ean_coverage == 0.25
    assert telemetry.physical_image_coverage == 0.5
    assert telemetry.physical_brand_coverage == 0.75
    assert telemetry.image_source_online == 1
    assert telemetry.image_source_crop == 1


def test_flyer_item_extraction_validates_image_bbox_and_tracks_rejections() -> None:
    """Validate 0-1000 bounds and 2%-90% area without failing the band."""
    from app.processing.flyer_extractor import count_bbox_telemetry

    valid = FlyerItemExtraction(
        name="Arroz 5kg",
        regular_price=19.90,
        image_bbox=[100, 100, 400, 500],
    )
    assert valid.image_bbox == [100, 100, 400, 500]

    # Out-of-order, out-of-range, too small (<2%), too large (>90%), wrong length.
    out_of_order = FlyerItemExtraction(name="Item 1", image_bbox=[400, 100, 100, 500])
    out_of_range = FlyerItemExtraction(name="Item 2", image_bbox=[-10, 100, 400, 500])
    too_small = FlyerItemExtraction(name="Item 3", image_bbox=[10, 10, 50, 50])
    too_large = FlyerItemExtraction(name="Item 4", image_bbox=[0, 0, 960, 960])
    wrong_len = FlyerItemExtraction(name="Item 5", image_bbox=[10, 20, 30])
    missing = FlyerItemExtraction(name="Item 6")

    for invalid in (out_of_order, out_of_range, too_small, too_large, wrong_len, missing):
        assert invalid.image_bbox is None

    band = PdfBand(page_number=1, band_index=0, image_bytes=b"", width=100, height=100)
    extraction = FlyerBandExtraction(
        items=[valid, out_of_order, out_of_range, too_small, too_large, wrong_len, missing]
    )
    present, rejected = count_bbox_telemetry([(band, extraction)])
    assert present == 1
    assert rejected == 5


def test_jauserve_collector_configures_jauserve_v1_prompt() -> None:
    """Pass `jauserve-v1` prompt version and custom prompt to `GeminiFlyerExtractor`."""
    from app.collectors.jauserve.flyer_collector import JauServeFlyerCollector
    from app.collectors.jauserve.flyer_parser import JAUSERVE_PROMPT_VERSION
    from app.config import Settings

    collector = JauServeFlyerCollector(settings=Settings(flyer_llm_api_key="fake-key"))
    extractor = collector._get_vision_extractor()
    assert extractor.prompt_version == JAUSERVE_PROMPT_VERSION
    assert extractor.prompt_version == "jauserve-v1"
    assert "image_bbox" in extractor._prompt  # type: ignore[attr-defined]
    assert "brand" in extractor._prompt.lower()  # type: ignore[attr-defined]


def test_crop_flyer_item_renders_jpeg_idempotently_and_rejects_invalid(tmp_path: Path) -> None:
    """Render valid crops, skip too-small/invalid boxes, and avoid overwriting files."""
    import pymupdf

    from app.processing.flyer_crops import crop_flyer_item
    from app.processing.pdf_slicer import slice_pdf_to_bands

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    shape = page.new_shape()
    shape.draw_rect(pymupdf.Rect(50, 50, 250, 250))
    shape.finish(color=(0.1, 0.2, 0.3), fill=(0.8, 0.4, 0.2))
    shape.commit()
    pdf_bytes = doc.tobytes()
    doc.close()

    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(pdf_bytes)
    bands = slice_pdf_to_bands(pdf_path, dpi=150, bands_per_page=2, overlap_ratio=0.1)
    assert bands[0].clip is not None

    media_dir = tmp_path / "media"
    crop_path = crop_flyer_item(
        pdf_path=pdf_path,
        pdf_sha256="abcdef0123456789abcdef0123456789",
        page_number=1,
        band_index=0,
        item_index=2,
        band_clip=bands[0].clip,
        image_bbox=[100, 100, 450, 550],
        media_dir=media_dir,
        supermarket_slug="jauserve",
    )
    assert crop_path is not None
    assert crop_path.exists()
    assert crop_path.name == "abcdef0123456789_1_0_2.jpg"
    first_bytes = crop_path.read_bytes()
    assert len(first_bytes) > 0

    # Idempotent: calling again returns the same path without overwriting.
    crop_path.write_bytes(b"sentinel")
    second_path = crop_flyer_item(
        pdf_path=pdf_path,
        pdf_sha256="abcdef0123456789abcdef0123456789",
        page_number=1,
        band_index=0,
        item_index=2,
        band_clip=bands[0].clip,
        image_bbox=[100, 100, 450, 550],
        media_dir=media_dir,
        supermarket_slug="jauserve",
    )
    assert second_path == crop_path
    assert crop_path.read_bytes() == b"sentinel"

    # Invalid bbox or too-small pixel dimensions return None without creating files.
    assert (
        crop_flyer_item(
            pdf_path=pdf_path,
            pdf_sha256="abcdef0123456789abcdef0123456789",
            page_number=1,
            band_index=0,
            item_index=3,
            band_clip=bands[0].clip,
            image_bbox=[400, 100, 100, 500],
            media_dir=media_dir,
        )
        is None
    )
    assert (
        crop_flyer_item(
            pdf_path=pdf_path,
            pdf_sha256="abcdef0123456789abcdef0123456789",
            page_number=1,
            band_index=0,
            item_index=4,
            band_clip=bands[0].clip,
            image_bbox=[100, 100, 250, 300],
            media_dir=media_dir,
            min_side_px=9999,
        )
        is None
    )
    assert not (media_dir / "jauserve" / "abcdef0123456789_1_0_3.jpg").exists()
    assert not (media_dir / "jauserve" / "abcdef0123456789_1_0_4.jpg").exists()

