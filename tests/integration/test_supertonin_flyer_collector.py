"""Integration tests for the `supertonin-physical` flyer collector and ingestion."""

import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import httpx
import pymupdf
import pytest

from app.collectors import get_collector, registered_slugs
from app.collectors.supertonin.flyer_collector import SupertoninFlyerCollector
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

SELECT_URL = "https://www.luiztonin.com.br/escolhaloja/mapa/10/ofertas"
LISTING_URL = "https://www.luiztonin.com.br/ofertas"
PDF_WEEKLY_URL = (
    "https://www.luiztonin.com.br/admin/uploads/offers/20261208/1796700001_abc/SP.pdf"
)
PDF_ONLINE_ONLY_URL = (
    "https://www.luiztonin.com.br/admin/uploads/offers/20261212/1796999999_jkl/Online%2012.12.pdf"
)

LISTING_HTML = """
<!DOCTYPE html>
<html>
<body>
  <header><span>Tonin Superatacado - Sao Carlos</span></header>
  <section class="ofertas">
    <div class="box-ofertas center-align box-ofertas-20">
      <a href="/admin/uploads/offers/20261208/1796700001_abc/SP.pdf">
        <img src="cover1.jpg" alt="Weekly Flyer" />
      </a>
      <p>Weekly Flyer</p>
      <p>VALIDADE DA OFERTA: 08/12/2099 A 13/12/2099</p>
    </div>
    <div class="box-ofertas center-align box-ofertas-20">
      <a href="/admin/uploads/offers/20261212/1796999999_jkl/Online%2012.12.pdf">
        <img src="cover2.jpg" alt="Deals 12.12" />
      </a>
      <p>Deals 12.12</p>
      <p>VALIDADE DA OFERTA: 12/12/2099 A 12/12/2099</p>
    </div>
  </section>
</body>
</html>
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
        self.prompt_version = "supertonin-v1"
        self.parser_version = "v1"
        self.calls = 0
        self._fail_band_once = fail_band_once

    async def extract_band(
        self,
        band: PdfBand,
        *,
        campaign_title: str | None = None,
    ) -> FlyerBandExtraction:
        """Return deterministic Super Tonin items for band 0 and empty items for others."""
        self.calls += 1
        if self._fail_band_once == (band.page_number, band.band_index):
            self._fail_band_once = None
            raise RuntimeError("429 rate limit")

        if band.band_index == 0 and campaign_title == "Weekly Flyer":
            return FlyerBandExtraction(
                pdf_valid_from="2099-12-08",
                pdf_valid_until="2099-12-13",
                items=[
                    FlyerItemExtraction(
                        name="White Rice 5kg",
                        brand="Brand A",
                        unit="5kg",
                        regular_price=None,
                        club_price=24.99,
                        club_type="meu_tonin",
                        requires_membership=True,
                    ),
                    FlyerItemExtraction(
                        name="Mixed Drink 269ml",
                        brand="Brand B",
                        unit="269ml",
                        regular_price=7.95,
                        min_quantity=6,
                        combo_unit_price=5.30,
                        combo_description="Buy 6 Pay 4",
                        limit_per_customer="8 combos per CPF",
                    ),
                ],
            )
        if band.band_index == 0 and campaign_title == "Deals 12.12":
            return FlyerBandExtraction(
                pdf_valid_from="2099-12-12",
                pdf_valid_until="2099-12-12",
                is_online_only=True,
                items=[
                    FlyerItemExtraction(
                        name="Website Exclusive Soda 2L",
                        regular_price=7.49,
                    )
                ],
            )
        return FlyerBandExtraction(
            pdf_valid_from="2099-12-08",
            pdf_valid_until="2099-12-13",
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


def _build_mock_client(
    weekly_pdf_bytes: bytes,
    online_pdf_bytes: bytes | None = None,
    *,
    robots_body: str = "User-agent: *\nDisallow:\n",
) -> httpx.AsyncClient:
    """Build an `httpx.AsyncClient` backed by a deterministic `MockTransport`."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text=robots_body)
        if url == SELECT_URL or url == LISTING_URL:
            return httpx.Response(200, text=LISTING_HTML)
        if url == PDF_WEEKLY_URL:
            return httpx.Response(200, content=weekly_pdf_bytes)
        if url == PDF_ONLINE_ONLY_URL:
            return httpx.Response(200, content=online_pdf_bytes or weekly_pdf_bytes)
        return httpx.Response(404, text="not found")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_supertonin_physical_is_registered() -> None:
    """Register `supertonin-physical` in the global collector registry."""
    assert "supertonin-physical" in registered_slugs()
    collector = get_collector("supertonin-physical")
    assert isinstance(collector, SupertoninFlyerCollector)


async def test_supertonin_flyer_collection_caches_isolates_and_preserves_website(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Run physical collection end-to-end, discard online-only flyers, and reuse cache."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
        flyer_bands_per_page=2,
        supertonin_flyers_enabled_campaigns="",
    )

    # Seed an existing online Super Tonin offer and supermarket website.
    sm_id = SupermarketRepository(conn).upsert(
        "supertonin",
        "Super Tonin",
        "https://www.supertonin.com.br",
        "Sao Carlos",
    )
    online_store_id = StoreRepository(conn).upsert(
        sm_id, "cd-8", "Super Tonin Sao Carlos", "Sao Carlos"
    )
    online_run_id = ScrapeRunRepository(conn).start(sm_id, online_store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="supertonin",
                store_region_key="cd-8",
                channel="online",
                external_id="online-99",
                name="Online Coffee 500g",
                brand="Brand X",
                unit="500g",
                raw_current_price="18.90",
                source_url="https://www.supertonin.com.br/p/99",
            )
        ],
        supermarket_slug="supertonin",
        store_region_key="cd-8",
        supermarket_id=sm_id,
        store_id=online_store_id,
        run_id=online_run_id,
        default_channel="online",
    )
    conn.commit()

    weekly_pdf_bytes = _make_pdf_bytes("weekly")
    online_pdf_bytes = _make_pdf_bytes("online-1212")
    extractor1 = CountingVisionExtractor()
    async with _build_mock_client(weekly_pdf_bytes, online_pdf_bytes) as client:
        collector1 = SupertoninFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=extractor1,
        )
        report1 = await run_collection(
            conn,
            "supertonin-physical",
            settings=settings,
            collector=collector1,
        )

    # 2 campaigns * 2 bands = 4 LLM calls on first run.
    assert extractor1.calls == 4
    assert report1.items_found == 2
    assert report1.items_new == 2
    assert report1.parse_errors == 0

    # `supermarkets.website` must remain the e-commerce URL, not luiztonin.com.br.
    sm_row = conn.execute("SELECT website FROM supermarkets WHERE id = ?", (sm_id,)).fetchone()
    assert sm_row["website"] == "https://www.supertonin.com.br"

    # Online offer must remain active alongside physical offers.
    online_offers = OfferRepository(conn).list_offers(
        supermarket="supertonin", channel="online"
    )
    assert len(online_offers.items) == 1
    assert online_offers.items[0].is_active is True

    # Only physical offers from Weekly Flyer exist; Deals 12.12 (online-only) was discarded.
    physical_offers = OfferRepository(conn).list_offers(
        supermarket="supertonin",
        channel="physical",
    )
    assert len(physical_offers.items) == 2
    names = {item.product_name for item in physical_offers.items}
    assert names == {"White Rice 5kg Brand A", "Mixed Drink 269ml Brand B"}

    # All physical offers are linked to `store-12` in `offer_stores`.
    store_rows = conn.execute(
        """
        SELECT o.id, s.region_key
        FROM offers o
        JOIN offer_stores os ON os.offer_id = o.id
        JOIN stores s ON s.id = os.store_id
        WHERE o.channel = 'physical'
        """
    ).fetchall()
    assert len(store_rows) == 2
    assert {row["region_key"] for row in store_rows} == {"store-12"}

    # Check Meu Tonin fields on White Rice.
    rice_row = conn.execute(
        """
        SELECT o.current_price, o.club_price, o.club_type, o.requires_membership
        FROM offers o
        JOIN products p ON p.id = o.product_id
        WHERE p.name = 'White Rice 5kg Brand A' AND o.channel = 'physical'
        """
    ).fetchone()
    assert Decimal(str(rice_row["current_price"])) == Decimal("24.99")
    assert rice_row["club_price"] is None
    assert rice_row["club_type"] == "meu_tonin"
    assert rice_row["requires_membership"] == 1

    # Scrape extractions include both flyer_listing and 4 flyer_pdf_band rows.
    extractions = ScrapeExtractionRepository(conn).list_by_run(report1.run_id)
    assert len(extractions) == 5

    # Re-run with the same PDFs -> 0 LLM calls (100% cache hit).
    extractor2 = CountingVisionExtractor()
    async with _build_mock_client(weekly_pdf_bytes, online_pdf_bytes) as client:
        collector2 = SupertoninFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=extractor2,
        )
        report2 = await run_collection(
            conn,
            "supertonin-physical",
            settings=settings,
            collector=collector2,
        )
    assert extractor2.calls == 0
    assert report2.items_found == 2
    assert report2.items_new == 0


async def test_supertonin_flyer_resumes_after_partial_band_failure(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Persist successful bands immediately and resume only failed bands on retry."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
        flyer_bands_per_page=2,
        supertonin_flyers_enabled_campaigns="weekly-flyer",
    )
    pdf_bytes = _make_pdf_bytes()
    extractor1 = CountingVisionExtractor(fail_band_once=(1, 1))

    async with _build_mock_client(pdf_bytes) as client:
        collector1 = SupertoninFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=extractor1,
        )
        with pytest.raises(CollectorError, match="Flyer extraction failed"):
            await run_collection(
                conn,
                "supertonin-physical",
                settings=settings,
                collector=collector1,
            )
    assert extractor1.calls == 2

    # Retry: only the failed band (1, 1) is called.
    extractor2 = CountingVisionExtractor()
    async with _build_mock_client(pdf_bytes) as client:
        collector2 = SupertoninFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=extractor2,
        )
        report2 = await run_collection(
            conn,
            "supertonin-physical",
            settings=settings,
            collector=collector2,
        )
    assert extractor2.calls == 1
    assert report2.items_found == 2


async def test_supertonin_flyer_respects_robots_txt_disallow(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Abort before fetching `/escolhaloja/mapa/10/ofertas` when disallowed by robots.txt."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        flyer_storage_dir=tmp_path / "flyers",
    )
    pdf_bytes = _make_pdf_bytes()
    extractor = CountingVisionExtractor()

    async with _build_mock_client(
        pdf_bytes,
        robots_body="User-agent: *\nDisallow: /escolhaloja/\n",
    ) as client:
        collector = SupertoninFlyerCollector(
            settings,
            http_client=client,
            vision_extractor=extractor,
        )
        with pytest.raises(RobotsDisallowedError):
            await run_collection(
                conn,
                "supertonin-physical",
                settings=settings,
                collector=collector,
            )


def test_supertonin_campaign_isolation_does_not_deactivate_other_campaigns(
    conn: sqlite3.Connection,
) -> None:
    """Deactivate missing offers only within the same `(supermarket, channel, campaign_key)`."""
    sm_id = SupermarketRepository(conn).upsert(
        "supertonin",
        "Super Tonin",
        "https://www.supertonin.com.br",
        "Sao Carlos",
    )
    store_id = StoreRepository(conn).upsert(
        sm_id, "store-12", "Super Tonin Sao Carlos", "Sao Carlos"
    )
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)

    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="supertonin",
                store_region_keys=["store-12"],
                channel="physical",
                campaign_key="campaign-a",
                store_scope="all",
                name="Product A",
                unit="1kg",
                raw_current_price="10.00",
                source_url=PDF_WEEKLY_URL,
            ),
            RawOffer(
                supermarket_slug="supertonin",
                store_region_keys=["store-12"],
                channel="physical",
                campaign_key="campaign-b",
                store_scope="all",
                name="Product B",
                unit="1kg",
                raw_current_price="20.00",
                source_url=PDF_WEEKLY_URL,
            ),
        ],
        supermarket_slug="supertonin",
        store_region_key=None,
        supermarket_id=sm_id,
        store_id=None,
        run_id=run_id,
        default_channel="physical",
        store_id_by_region={"store-12": store_id},
    )
    conn.commit()

    # Re-ingesting only campaign-a without Product A deactivates Product A, not Product B.
    run_id2 = ScrapeRunRepository(conn).start(sm_id, store_id)
    ProductRepository(conn).deactivate_missing_offers(
        supermarket_id=sm_id,
        store_id=None,
        channel="physical",
        campaign_key="campaign-a",
        seen_product_ids=set(),
    )
    ScrapeRunRepository(conn).finish(run_id2, status="success", items_found=0)
    conn.commit()

    active = OfferRepository(conn).list_offers(supermarket="supertonin", channel="physical")
    assert [item.product_name for item in active.items] == ["Product B"]
