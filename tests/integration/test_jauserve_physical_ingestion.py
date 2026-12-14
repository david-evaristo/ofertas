"""Integration tests for the `jauserve-physical` flyer collector and ingestion."""

import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import httpx
import pymupdf
import pytest

from app.collectors import get_collector, registered_slugs
from app.collectors.jauserve.flyer_collector import JauServeFlyerCollector
from app.config import Settings
from app.domain.exceptions import RobotsDisallowedError
from app.domain.schemas import FlyerBandExtraction, FlyerItemExtraction, RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    OfferRepository,
    ProductRepository,
    ScrapeExtractionRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.normalizer import make_dedup_key
from app.processing.pdf_slicer import PdfBand
from app.services.ingestion import ingest_raw_offers, run_collection

LISTING_URL = "https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/"
PDF_URL = "https://jauservesupermercados.com.br/wp-content/uploads/2026/12/weekend_flyer.pdf"

LISTING_HTML = """
<div class="tabloid-grid">
  <article class="tabloid-card">
    <h3>Ofertas Final de Semana</h3>
    <p>Valido de 11/12/2026 ate 31/12/2099</p>
    <a href="/wp-content/uploads/2026/12/weekend_flyer.pdf">Baixar</a>
  </article>
</div>
"""


def _make_pdf_bytes() -> bytes:
    """Create a 1-page synthetic PDF in memory."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    shape = page.new_shape()
    shape.draw_rect(pymupdf.Rect(10, 10, 585, 832))
    shape.finish(color=(0, 0, 0), fill=(1, 1, 1))
    shape.commit()
    try:
        return doc.tobytes()
    finally:
        doc.close()


class CountingVisionExtractor:
    """Fake vision extractor that counts calls and returns deterministic offers."""

    def __init__(self) -> None:
        """Initialize call counter and model metadata."""
        self.model_name = "gemini-2.5-flash"
        self.prompt_version = "v1"
        self.parser_version = "v1"
        self.calls = 0

    async def extract_band(
        self,
        band: PdfBand,
        *,
        campaign_title: str | None = None,
    ) -> FlyerBandExtraction:
        """Return deterministic flyer items for band 0 and empty items for others."""
        self.calls += 1
        if band.band_index == 0:
            return FlyerBandExtraction(
                pdf_valid_from="2026-12-11",
                pdf_valid_until="2099-12-31",
                items=[
                    FlyerItemExtraction(
                        name="Arroz 7 Povos Tipo 1 5kg",
                        brand="7 Povos",
                        unit="un",
                        category="Mercearia",
                        regular_price=18.90,
                        club_price=16.90,
                        club_type="jauserve_plus",
                        limit_per_customer="3 unidades por cliente",
                        store_scope="all",
                    ),
                    FlyerItemExtraction(
                        name="Orquidea Phalaenopsis Pote 12",
                        unit="un",
                        category="Floricultura",
                        regular_price=32.98,
                        only_stores=["10", "22", "32"],
                        store_scope="specific",
                    ),
                ],
            )
        return FlyerBandExtraction(
            pdf_valid_from="2026-12-11",
            pdf_valid_until="2099-12-31",
            items=[],
        )


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


def test_jauserve_physical_collector_is_registered() -> None:
    """Expose `jauserve-physical` in the global collector registry."""
    assert "jauserve-physical" in registered_slugs()
    collector = get_collector("jauserve-physical", Settings(_env_file=None))  # type: ignore[call-arg]
    assert collector.supermarket_slug == "jauserve"


async def test_jauserve_physical_end_to_end_caching_and_channel_isolation(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """Persist PDFs, band extractions, club prices, offer_stores, and reuse cache."""
    pdf_bytes = _make_pdf_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == LISTING_URL:
            return httpx.Response(200, text=LISTING_HTML)
        if url == PDF_URL:
            return httpx.Response(200, content=pdf_bytes)
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
        flyer_dpi=72,
        flyer_bands_per_page=2,
    )

    # Seed an existing online offer for jauserve to verify channel isolation.
    sup_id = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "Sao Carlos"
    )
    online_store_id = StoreRepository(conn).upsert(
        sup_id, "13560-190", "Jau Serve (13560-190)", "Sao Carlos"
    )
    from app.persistence.repositories import ScrapeRunRepository

    online_run = ScrapeRunRepository(conn).start(sup_id, online_store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="13560-190",
                external_id="online-1",
                name="Leite Integral 1L",
                raw_current_price="4.99",
                source_url="https://www.jauserve.com.br/leite",
            )
        ],
        supermarket_slug="jauserve",
        store_region_key="13560-190",
        supermarket_id=sup_id,
        store_id=online_store_id,
        run_id=online_run,
    )
    conn.commit()

    # First physical run: calls extractor for both bands.
    extractor = CountingVisionExtractor()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        collector = JauServeFlyerCollector(
            settings,
            http_client=http_client,
            vision_extractor=extractor,
        )
        report1 = await run_collection(
            conn,
            "jauserve-physical",
            settings=settings,
            collector=collector,
        )

    assert report1.status == "success"
    assert report1.items_found == 2
    assert extractor.calls == 2

    saved_pdfs = list((tmp_path / "flyers" / "jauserve").glob("*.pdf"))
    assert len(saved_pdfs) == 1

    extractions = ScrapeExtractionRepository(conn).list_by_run(report1.run_id)
    # 1 flyer_listing + 2 flyer_pdf_band rows
    assert len(extractions) == 3

    offers_repo = OfferRepository(conn)
    products_repo = ProductRepository(conn)

    # Online offer remains active
    online_offers = offers_repo.list_offers(channel="online", active=True)
    assert online_offers.total == 1
    assert online_offers.items[0].product_name == "Leite Integral 1L"

    # Physical offers have regular_price as current_price and club_price separated
    physical_offers = offers_repo.list_offers(channel="physical", active=True, sort="price_asc")
    assert physical_offers.total == 2
    rice, orchid = physical_offers.items
    assert rice.current_price == Decimal("18.90")
    assert rice.club_price == Decimal("16.90")
    assert rice.club_type == "jauserve_plus"
    assert rice.store_scope == "all"
    assert len(products_repo.list_offer_store_ids(rice.id)) == 8

    assert orchid.current_price == Decimal("32.98")
    assert orchid.store_scope == "specific"
    assert len(products_repo.list_offer_store_ids(orchid.id)) == 3

    # Second physical run with same PDF: 0 LLM calls!
    extractor2 = CountingVisionExtractor()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client2:
        collector2 = JauServeFlyerCollector(
            settings,
            http_client=http_client2,
            vision_extractor=extractor2,
        )
        report2 = await run_collection(
            conn,
            "jauserve-physical",
            settings=settings,
            collector=collector2,
        )

    assert report2.status == "success"
    assert report2.items_found == 2
    assert extractor2.calls == 0


class EnrichingVisionExtractor(CountingVisionExtractor):
    """Return a flyer item whose name matches an online catalog product."""

    async def extract_band(
        self,
        band: PdfBand,
        *,
        campaign_title: str | None = None,
    ) -> FlyerBandExtraction:
        """Return one physical item with the same name but a different unit."""
        self.calls += 1
        if band.band_index == 0:
            return FlyerBandExtraction(
                pdf_valid_from="2026-12-11",
                pdf_valid_until="2099-12-31",
                items=[
                    FlyerItemExtraction(
                        name="Arroz 7 Povos Tipo 1 5kg",
                        brand="7 Povos",
                        unit="pacote",
                        category="Mercearia",
                        regular_price=18.90,
                    )
                ],
            )
        return FlyerBandExtraction(items=[])


async def test_jauserve_physical_enriches_offers_from_online_catalog(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """Fill missing physical EAN/image from the online catalog and report gains."""
    pdf_bytes = _make_pdf_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == LISTING_URL:
            return httpx.Response(200, text=LISTING_HTML)
        if url == PDF_URL:
            return httpx.Response(200, content=pdf_bytes)
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
        flyer_dpi=72,
        flyer_bands_per_page=2,
    )

    sup_id = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "Sao Carlos"
    )
    online_store_id = StoreRepository(conn).upsert(
        sup_id, "13560-190", "Jau Serve (13560-190)", "Sao Carlos"
    )
    from app.persistence.repositories import ScrapeRunRepository

    online_run = ScrapeRunRepository(conn).start(sup_id, online_store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="13560-190",
                external_id="online-rice",
                ean="7891000315507",
                name="Arroz 7 Povos Tipo 1 5kg",
                brand="7 Povos",
                unit="un",
                image_url="https://cdn.example.com/arroz-7-povos.jpg",
                raw_current_price="19.90",
                source_url="https://www.jauserve.com.br/7891000315507.html",
            )
        ],
        supermarket_slug="jauserve",
        store_region_key="13560-190",
        supermarket_id=sup_id,
        store_id=online_store_id,
        run_id=online_run,
    )
    conn.commit()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        collector = JauServeFlyerCollector(
            settings,
            http_client=http_client,
            vision_extractor=EnrichingVisionExtractor(),
        )
        report = await run_collection(
            conn,
            "jauserve-physical",
            settings=settings,
            collector=collector,
        )

    assert report.status == "success"
    assert report.telemetry is not None
    assert report.telemetry.enriched_offers == 1
    assert report.telemetry.enriched_ean == 1
    assert report.telemetry.enriched_image_url == 1

    physical_key = make_dedup_key("Arroz 7 Povos Tipo 1 5kg", "7 Povos", "pacote")
    row = conn.execute(
        "SELECT ean, image_url FROM products WHERE dedup_key = ?",
        (physical_key,),
    ).fetchone()
    assert row is not None
    assert row["ean"] == "7891000315507"
    assert row["image_url"] == "https://cdn.example.com/arroz-7-povos.jpg"


async def test_jauserve_physical_respects_robots_txt(tmp_path: Path) -> None:
    """Refuse to fetch flyer listing when disallowed by robots.txt."""

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /tabloides/\n")
        return httpx.Response(200, text=LISTING_HTML)

    settings = Settings(_env_file=None, flyer_storage_dir=tmp_path / "flyers")  # type: ignore[call-arg]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        collector = JauServeFlyerCollector(
            settings,
            http_client=http_client,
            vision_extractor=CountingVisionExtractor(),
        )
        with pytest.raises(RobotsDisallowedError):
            await collector.collect()


async def test_jauserve_physical_crop_pipeline_preserves_online_image_and_idempotency(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Crop flyer photos only when enabled, never overwrite online images, and keep hash stable."""
    from app.persistence.repositories import ScrapeRunRepository

    sm_id = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "Sao Carlos"
    )
    online_store_id = StoreRepository(conn).upsert(
        sm_id, "13560-190", "Jau Serve (13560-190)", "Sao Carlos"
    )
    online_run = ScrapeRunRepository(conn).start(sm_id, online_store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="13560-190",
                external_id="online-arroz-1",
                ean="7891000315507",
                name="Arroz 7 Povos Tipo 1 5kg",
                brand="7 Povos",
                unit="pacote",
                image_url="https://cdn.example.com/arroz-7-povos.jpg",
                raw_current_price="22.90",
                source_url="https://www.jauserve.com.br/online-arroz-1.html",
            )
        ],
        supermarket_slug="jauserve",
        store_region_key="13560-190",
        supermarket_id=sm_id,
        store_id=online_store_id,
        run_id=online_run,
    )
    conn.commit()

    class CropVisionExtractor:
        model_name = "gemini-2.5-flash"
        prompt_version = "jauserve-v1"
        parser_version = "v1"

        async def extract_band(
            self,
            band: PdfBand,
            *,
            campaign_title: str | None = None,
        ) -> FlyerBandExtraction:
            if band.band_index == 0:
                return FlyerBandExtraction(
                    pdf_valid_from="2026-12-11",
                    pdf_valid_until="2099-12-31",
                    items=[
                        FlyerItemExtraction(
                            name="Arroz 7 Povos Tipo 1 5kg",
                            brand="7 Povos",
                            unit="pacote",
                            category="Mercearia",
                            regular_price=18.90,
                            image_bbox=[100, 100, 450, 600],
                        ),
                        FlyerItemExtraction(
                            name="Bolo de Churros Jauserve 300g",
                            brand=None,
                            unit="un",
                            category="Padaria",
                            regular_price=14.90,
                            image_bbox=[500, 100, 880, 600],
                        ),
                    ],
                )
            return FlyerBandExtraction()

    pdf_bytes = _make_pdf_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == PDF_URL:
            return httpx.Response(200, content=pdf_bytes)
        return httpx.Response(200, text=LISTING_HTML)

    # First, with flag disabled (default): no crop files created.
    disabled_settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        flyer_storage_dir=tmp_path / "flyers",
        flyer_media_dir=tmp_path / "media",
        jauserve_flyer_crops_enabled=False,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        report_disabled = await run_collection(
            conn,
            "jauserve-physical",
            settings=disabled_settings,
            collector=JauServeFlyerCollector(
                disabled_settings,
                http_client=http_client,
                vision_extractor=CropVisionExtractor(),
            ),
        )
    assert report_disabled.telemetry is not None
    assert report_disabled.telemetry.image_crop_added == 0
    assert report_disabled.telemetry.image_source_online == 1
    assert report_disabled.telemetry.image_source_crop == 0

    # Enable crops: only the unenriched product gets a crop; online image is preserved.
    enabled_settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        flyer_storage_dir=tmp_path / "flyers",
        flyer_media_dir=tmp_path / "media",
        jauserve_flyer_crops_enabled=True,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        report_first = await run_collection(
            conn,
            "jauserve-physical",
            settings=enabled_settings,
            collector=JauServeFlyerCollector(
                enabled_settings,
                http_client=http_client,
                vision_extractor=CropVisionExtractor(),
            ),
        )
    assert report_first.telemetry is not None
    assert report_first.telemetry.image_crop_added == 1
    assert report_first.telemetry.image_crop_skipped == 1
    assert report_first.telemetry.image_source_online == 1
    assert report_first.telemetry.image_source_crop == 1

    arroz_row = conn.execute(
        "SELECT image_url FROM products WHERE dedup_key = ?",
        (make_dedup_key("Arroz 7 Povos Tipo 1 5kg", "7 Povos", "pacote"),),
    ).fetchone()
    bolo_row = conn.execute(
        "SELECT image_url FROM products WHERE dedup_key = ?",
        (make_dedup_key("Bolo de Churros Jauserve 300g", None, "un"),),
    ).fetchone()
    assert arroz_row["image_url"] == "https://cdn.example.com/arroz-7-povos.jpg"
    assert bolo_row["image_url"] is not None
    assert str(bolo_row["image_url"]).startswith("/api/media/jauserve/")

    hashes_before = [
        row["content_hash"]
        for row in conn.execute(
            "SELECT content_hash FROM offers WHERE channel = 'physical' ORDER BY id"
        ).fetchall()
    ]

    # Second run: 0 new offers and content_hash unchanged.
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        report_second = await run_collection(
            conn,
            "jauserve-physical",
            settings=enabled_settings,
            collector=JauServeFlyerCollector(
                enabled_settings,
                http_client=http_client,
                vision_extractor=CropVisionExtractor(),
            ),
        )
    assert report_second.items_new == 0
    hashes_after = [
        row["content_hash"]
        for row in conn.execute(
            "SELECT content_hash FROM offers WHERE channel = 'physical' ORDER BY id"
        ).fetchall()
    ]
    assert len(hashes_after) == 2
    assert hashes_after == hashes_before
