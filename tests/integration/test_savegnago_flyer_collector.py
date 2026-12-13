"""Integration tests for the `savegnago-physical` flyer collector and ingestion."""

import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import httpx
import pymupdf
import pytest

from app.collectors import get_collector, registered_slugs
from app.collectors.savegnago.flyer_collector import SavegnagoFlyerCollector
from app.config import Settings
from app.domain.exceptions import CollectorError, RobotsDisallowedError
from app.domain.schemas import FlyerBandExtraction, FlyerItemExtraction, RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    OfferRepository,
    ProductRepository,
    ScrapeExtractionRepository,
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.pdf_slicer import PdfBand
from app.services.ingestion import ingest_raw_offers, run_collection

LISTING_URL = "https://www.savegnago.com.br/saocarlos"
PDF_WEEKLY_URL = "https://imagens.savegnagoonline.com.br/jornal-semanal-app/Sao_Carlos.pdf"
PDF_BIWEEKLY_URL = "https://imagens.savegnagoonline.com.br/buckup/Revista_festivais.pdf"

LISTING_HTML = """
<div class="savegnagoio-custom-apps-1-x-containerJornalFiles">
  <a class="savegnagoio-custom-apps-1-x-jornalFile"
     href="https://imagens.savegnagoonline.com.br/jornal-semanal-app/Sao_Carlos.pdf">
    <div class="savegnagoio-custom-apps-1-x-jornalFileContent">
      <p class="savegnagoio-custom-apps-1-x-jornalFileTitle">Ofertas da Semana</p>
      <span class="savegnagoio-custom-apps-1-x-jornalFileLink">Clique e confira</span>
    </div>
  </a>
  <a class="savegnagoio-custom-apps-1-x-jornalFile"
     href="https://imagens.savegnagoonline.com.br/buckup/Revista_festivais.pdf">
    <div class="savegnagoio-custom-apps-1-x-jornalFileContent">
      <p class="savegnagoio-custom-apps-1-x-jornalFileTitle">Revista Quinzenal</p>
      <span class="savegnagoio-custom-apps-1-x-jornalFileLink">Clique e confira</span>
    </div>
  </a>
</div>
"""


def _make_pdf_bytes(text: str = "") -> bytes:
    """Create a 1-page synthetic PDF in memory."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    if text:
        page.insert_text((72, 100), text)
    else:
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

    def __init__(self, *, fail_band_once: tuple[int, int] | None = None) -> None:
        """Initialize call counter, model metadata, and optional one-shot failure."""
        self.model_name = "gemini-2.5-flash"
        self.prompt_version = "savegnago-v1"
        self.parser_version = "v1"
        self.calls = 0
        self._fail_band_once = fail_band_once

    async def extract_band(
        self,
        band: PdfBand,
        *,
        campaign_title: str | None = None,
    ) -> FlyerBandExtraction:
        """Return deterministic Savegnago items for band 0 and empty items for others."""
        self.calls += 1
        if self._fail_band_once == (band.page_number, band.band_index):
            self._fail_band_once = None
            raise RuntimeError("429 rate limit")

        if band.band_index == 0 and campaign_title == "Ofertas da Semana":
            return FlyerBandExtraction(
                pdf_valid_from="2026-12-10",
                pdf_valid_until="2099-12-13",
                items=[
                    FlyerItemExtraction(
                        name="Cafe Caboclo 500g",
                        brand="Caboclo",
                        unit="500g",
                        regular_price=22.90,
                        club_price=19.90,
                        club_type="save_ganhe",
                        item_valid_until="2099-12-12",
                    )
                ],
            )
        if band.band_index == 0 and campaign_title == "Revista Quinzenal":
            return FlyerBandExtraction(
                pdf_valid_from="2026-12-07",
                pdf_valid_until="2099-12-20",
                campaign_only_stores=["29", "35"],
                items=[
                    FlyerItemExtraction(
                        name="Arroz Tipo 1 4R 5kg",
                        brand="4R",
                        unit="5kg",
                        regular_price=19.90,
                        club_price=18.90,
                        club_type="nosso_cartao",
                    )
                ],
            )
        return FlyerBandExtraction(items=[])


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


def test_savegnago_physical_collector_is_registered() -> None:
    """Expose `savegnago-physical` in the global collector registry."""
    assert "savegnago-physical" in registered_slugs()
    collector = get_collector("savegnago-physical", Settings(_env_file=None))  # type: ignore[call-arg]
    assert collector.supermarket_slug == "savegnago"


async def test_savegnago_physical_end_to_end_caching_stores_and_channel_isolation(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """Persist PDFs, band extractions, store scopes, and isolate online offers."""
    weekly_pdf = _make_pdf_bytes("Ofertas validas de 10 a 13/12/2099")
    biweekly_pdf = _make_pdf_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://www.savegnago.com.br/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == "https://imagens.savegnagoonline.com.br/robots.txt":
            return httpx.Response(404)
        if url == LISTING_URL:
            return httpx.Response(200, text=LISTING_HTML)
        if url == PDF_WEEKLY_URL:
            return httpx.Response(200, content=weekly_pdf)
        if url == PDF_BIWEEKLY_URL:
            return httpx.Response(200, content=biweekly_pdf)
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
        flyer_dpi=72,
        flyer_bands_per_page=2,
    )

    # Seed an online Savegnago offer to ensure physical collection never deactivates it.
    sup_id = SupermarketRepository(conn).upsert(
        "savegnago", "Savegnago", "https://www.savegnago.com.br", "Sao Carlos"
    )
    online_store_id = StoreRepository(conn).upsert(
        sup_id, "13563-150", "Savegnago Sao Carlos (13563-150)", "Sao Carlos"
    )
    online_run = ScrapeRunRepository(conn).start(sup_id, online_store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="13563-150",
                external_id="online-1",
                name="Produto So Online 1kg",
                unit="1kg",
                raw_current_price=Decimal("10.00"),
                source_url="https://www.savegnago.com.br/produto-so-online",
            ),
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="13563-150",
                external_id="online-cafe-1",
                ean="7891000100103",
                name="Cafe Caboclo 500g",
                brand="Caboclo",
                unit="500g",
                image_url="https://savegnago.vteximg.com.br/cafe.jpg",
                raw_current_price=Decimal("24.90"),
                source_url="https://www.savegnago.com.br/cafe-caboclo",
            ),
        ],
        supermarket_slug="savegnago",
        store_region_key="13563-150",
        supermarket_id=sup_id,
        store_id=online_store_id,
        run_id=online_run,
        default_channel="online",
    )
    conn.commit()

    extractor1 = CountingVisionExtractor()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector1 = SavegnagoFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=extractor1,
        )
        report1 = await run_collection(
            conn,
            "savegnago-physical",
            settings=settings,
            collector=collector1,
        )

    assert report1.status == "success"
    assert report1.items_found == 2
    assert extractor1.calls == 4  # 2 PDFs * 2 bands

    offers_repo = OfferRepository(conn)
    physical_page = offers_repo.list_offers(
        supermarket="savegnago", channel="physical", active=True
    )
    online_page = offers_repo.list_offers(
        supermarket="savegnago", channel="online", active=True
    )
    assert physical_page.total == 2
    assert online_page.total == 2
    assert any(o.product_name == "Produto So Online 1kg" for o in online_page.items)

    by_campaign = {offer.campaign_key: offer for offer in physical_page.items}
    cafe = by_campaign["ofertas-da-semana"]
    assert cafe.club_type == "save_ganhe"
    assert cafe.current_price == Decimal("22.90")
    assert cafe.club_price == Decimal("19.90")
    assert cafe.image_url == "https://savegnago.vteximg.com.br/cafe.jpg"
    assert cafe.store_scope == "all"
    assert len(ProductRepository(conn).list_offer_store_ids(cafe.id)) == 3

    arroz = by_campaign["revista-quinzenal"]
    assert arroz.club_type == "nosso_cartao"
    assert arroz.store_scope == "specific"
    assert len(ProductRepository(conn).list_offer_store_ids(arroz.id)) == 2

    extractions = ScrapeExtractionRepository(conn).list_by_run(report1.run_id)
    assert len(extractions) == 5  # 1 HTML listing + 4 PDF bands

    # Re-run with same PDFs: 0 vision calls (100% cache hit).
    extractor2 = CountingVisionExtractor()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector2 = SavegnagoFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=extractor2,
        )
        report2 = await run_collection(
            conn,
            "savegnago-physical",
            settings=settings,
            collector=collector2,
        )
    assert report2.status == "success"
    assert extractor2.calls == 0


async def test_savegnago_physical_resumes_partial_band_failure(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """Resume only failed bands on a subsequent run without re-calling succeeded bands."""
    weekly_pdf = _make_pdf_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == LISTING_URL:
            return httpx.Response(200, text=LISTING_HTML)
        if url == PDF_WEEKLY_URL:
            return httpx.Response(200, content=weekly_pdf)
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
        flyer_dpi=72,
        flyer_bands_per_page=2,
        savegnago_flyers_enabled_campaigns="ofertas-da-semana",
    )

    failing_extractor = CountingVisionExtractor(fail_band_once=(1, 1))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector = SavegnagoFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=failing_extractor,
        )
        with pytest.raises(CollectorError):
            await run_collection(
                conn,
                "savegnago-physical",
                settings=settings,
                collector=collector,
            )
    assert failing_extractor.calls == 2

    resumed_extractor = CountingVisionExtractor()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector2 = SavegnagoFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=resumed_extractor,
        )
        report = await run_collection(
            conn,
            "savegnago-physical",
            settings=settings,
            collector=collector2,
        )
    assert report.status == "success"
    assert resumed_extractor.calls == 1


async def test_savegnago_physical_respects_multi_host_robots_and_allowlist(
    tmp_path: Path,
) -> None:
    """Block PDFs disallowed by `imagens.savegnagoonline.com.br` robots.txt or outside allowlist."""

    def handler_disallowed(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://www.savegnago.com.br/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == "https://imagens.savegnagoonline.com.br/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /jornal-semanal-app/\n")
        if url == LISTING_URL:
            return httpx.Response(200, text=LISTING_HTML)
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
        savegnago_flyers_enabled_campaigns="ofertas-da-semana",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_disallowed)) as client:
        collector = SavegnagoFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=CountingVisionExtractor(),
        )
        with pytest.raises(RobotsDisallowedError):
            await collector.collect()
