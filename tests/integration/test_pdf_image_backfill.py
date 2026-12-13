"""Offline integration tests for local PDF XObject image backfill."""

import hashlib
import sqlite3
from pathlib import Path

import pymupdf
import pytest

from app.config import Settings
from app.domain.schemas import RawExtraction, RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    ScrapeExtractionRepository,
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.services.ingestion import ingest_raw_offers
from app.services.pdf_image_backfill import backfill_pdf_images


@pytest.fixture()
def conn() -> sqlite3.Connection:
    """Create an in-memory SQLite database initialized with the full schema."""
    db = connect(":memory:")
    init_db(db)
    yield db
    db.close()


def _make_png_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Create a solid-color PNG in memory."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pix.set_rect(pix.irect, rgb)
    return pix.tobytes("png")


def test_backfill_pdf_images_updates_missing_only_and_is_idempotent(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """PDF backfill should populate missing image_url without overwriting existing ones."""
    pdf_path = tmp_path / "flyer.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((80, 120), "Panettone Bauducco Frutas 400g", fontsize=12)
    page.insert_image(
        pymupdf.Rect(80, 140, 220, 280),
        stream=_make_png_bytes(140, 140, (200, 60, 40)),
    )
    page.insert_text((80, 420), "Soda BrandX 2L", fontsize=12)
    page.insert_image(
        pymupdf.Rect(80, 440, 180, 560),
        stream=_make_png_bytes(100, 120, (40, 120, 200)),
    )
    doc.save(str(pdf_path))
    doc.close()

    pdf_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    source_url = "https://example.test/flyer.pdf"

    sm_id = SupermarketRepository(conn).upsert(
        "savegnago", "Savegnago", "https://www.savegnago.com.br", "Sao Carlos"
    )
    store_id = StoreRepository(conn).upsert(sm_id, "store-29", "Store 29", "Sao Carlos")
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)

    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="store-29",
                channel="physical",
                campaign_key="ofertas-da-semana",
                name="Panettone Bauducco frutas 400g",
                brand="Bauducco",
                unit="400g",
                raw_current_price="21.90",
                source_url=source_url,
            ),
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="store-29",
                channel="physical",
                campaign_key="ofertas-da-semana",
                name="Soda BrandX 2L",
                brand="BrandX",
                unit="2L",
                image_url="https://cdn.example.test/existing.jpg",
                raw_current_price="8.90",
                source_url=source_url,
            ),
        ],
        supermarket_slug="savegnago",
        store_region_key="store-29",
        supermarket_id=sm_id,
        store_id=store_id,
        run_id=run_id,
        default_channel="physical",
    )

    ScrapeExtractionRepository(conn).insert(
        RawExtraction(
            scrape_run_id=run_id,
            supermarket_id=sm_id,
            store_id=store_id,
            channel="physical",
            campaign_key="ofertas-da-semana",
            extraction_type="flyer_pdf_band",
            source_url=source_url,
            file_path=str(pdf_path),
            file_size_bytes=pdf_path.stat().st_size,
            page_number=1,
            band_index=0,
            http_status=200,
            payload_sha256=pdf_sha,
            raw_payload="{}",
        )
    )
    conn.commit()

    settings = Settings(
        flyer_media_dir=tmp_path / "media",
        flyer_media_url_prefix="/api/media",
    )

    dry = backfill_pdf_images(conn, settings, supermarkets=["savegnago"], dry_run=True)
    assert dry.products_checked == 1
    assert dry.products_updated == 1
    assert dry.images_extracted == 0

    report1 = backfill_pdf_images(conn, settings, supermarkets=["savegnago"])
    assert report1.products_checked == 1
    assert report1.pdfs_opened == 1
    assert report1.images_extracted == 1
    assert report1.products_updated == 1

    panettone_row = conn.execute(
        "SELECT image_url FROM products WHERE name = 'Panettone Bauducco frutas 400g'"
    ).fetchone()
    assert panettone_row["image_url"].startswith(f"/api/media/savegnago/{pdf_sha[:12]}_")
    assert panettone_row["image_url"].endswith(".png")

    extracted_file = settings.flyer_media_dir / "savegnago" / Path(panettone_row["image_url"]).name
    assert extracted_file.exists()

    # Existing image_url must remain untouched.
    soda_row = conn.execute(
        "SELECT image_url FROM products WHERE name = 'Soda BrandX 2L'"
    ).fetchone()
    assert soda_row["image_url"] == "https://cdn.example.test/existing.jpg"

    # Second run is idempotent.
    report2 = backfill_pdf_images(conn, settings, supermarkets=["savegnago"])
    assert report2.products_checked == 0
    assert report2.products_updated == 0
