"""Offline integration tests for Savegnago sitemap catalog synchronization."""

import sqlite3
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.domain.schemas import RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.services.ingestion import ingest_raw_offers
from app.services.savegnago_catalog_sync import sync_savegnago_catalog

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


@pytest.fixture()
def conn() -> sqlite3.Connection:
    """Create an in-memory SQLite database initialized with the full schema."""
    db = connect(":memory:")
    init_db(db)
    yield db
    db.close()


def _seed_savegnago_products(
    conn: sqlite3.Connection,
    items: list[tuple[str, str | None, str, str | None]],
) -> list[int]:
    """Seed active Savegnago physical products + offers and return their product IDs."""
    sm_id = SupermarketRepository(conn).upsert(
        "savegnago", "Savegnago", "https://www.savegnago.com.br", "Sao Carlos"
    )
    store_id = StoreRepository(conn).upsert(sm_id, "store-29", "Store 29", "Sao Carlos")
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)
    raw_offers = [
        RawOffer(
            supermarket_slug="savegnago",
            store_region_key="store-29",
            channel="physical",
            campaign_key="ofertas-da-semana",
            ean=ean,
            name=name,
            brand=brand,
            unit=unit,
            raw_current_price="6.95",
            source_url="https://imagens.savegnagoonline.com.br/jornal-semanal-app/Sao_Carlos.pdf",
        )
        for name, brand, unit, ean in items
    ]
    ingest_raw_offers(
        conn,
        raw_offers,
        supermarket_slug="savegnago",
        store_region_key="store-29",
        supermarket_id=sm_id,
        store_id=store_id,
        run_id=run_id,
        default_channel="physical",
    )
    conn.commit()
    ids: list[int] = []
    for name, _brand, _unit, _ean in items:
        row = conn.execute(
            "SELECT id FROM products WHERE supermarket_id = ? AND name = ?",
            (sm_id, name),
        ).fetchone()
        ids.append(int(row["id"]))
    return ids


async def test_sync_savegnago_catalog_populates_reference_and_backfills_products(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Sync should fetch matched PDPs once, populate `catalog_reference`, and update `products`."""
    p_cameratta, p_existing_ean = _seed_savegnago_products(
        conn,
        [
            ("Toalha de papel Cameratta 55 folhas com 2 rolos", "Cameratta", "un", None),
            ("Leite UHT Jussara Integral 1L", "Jussara", "1L", "7891000100103"),
        ],
    )

    sitemap_index_xml = (FIXTURES_DIR / "savegnago_sitemap_index.xml").read_text(encoding="utf-8")
    product_sitemap_xml = (FIXTURES_DIR / "savegnago_product_sitemap.xml").read_text(
        encoding="utf-8"
    )
    pdp_html = (FIXTURES_DIR / "savegnago_pdp.html").read_text(encoding="utf-8")

    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        if url.endswith("/robots.txt"):
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow: /leite-uht-jussara-1l-integral/p\nAllow: /\n",
            )
        if url.endswith("/sitemap.xml"):
            return httpx.Response(200, text=sitemap_index_xml)
        if url.endswith("/sitemap/product-0.xml"):
            return httpx.Response(200, text=product_sitemap_xml)
        if url.endswith("/sitemap/product-1.xml"):
            return httpx.Response(200, text="<urlset></urlset>")
        if url.endswith("/toalha-papel-cameratta-com-2-55-folhas/p"):
            return httpx.Response(200, text=pdp_html)
        raise AssertionError(f"Unexpected URL requested: {url}")

    settings = Settings(
        savegnago_sitemap_cache_path=tmp_path / "sitemap_cache.json",
        savegnago_pdp_min_delay_seconds=0.0,
        savegnago_pdp_max_delay_seconds=0.0,
    )

    offers_before = conn.execute("SELECT COUNT(*) FROM offers").fetchone()[0]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        report1 = await sync_savegnago_catalog(conn, settings, http_client=client)

    assert report1.sitemap_urls_loaded == 4
    assert report1.products_checked == 2
    assert report1.sitemap_matched == 2
    assert report1.pdp_fetched == 1
    assert report1.reference_upserted == 1
    assert report1.products_updated >= 1
    # Disallowed URL must never be requested.
    assert "https://www.savegnago.com.br/leite-uht-jussara-1l-integral/p" not in requested_urls

    row = conn.execute(
        "SELECT ean, image_url, external_id, sku_id FROM products WHERE id = ?",
        (p_cameratta,),
    ).fetchone()
    assert row["ean"] == "7896104995594"
    assert (
        row["image_url"]
        == "https://savegnagoio.vtexassets.com/arquivos/ids/360817/ToalhaPapelCamerattaCom255Folhas.jpg"
    )
    assert row["external_id"] == "87574"
    assert row["sku_id"] == "8181"

    # Existing EAN must remain untouched.
    existing_row = conn.execute(
        "SELECT ean FROM products WHERE id = ?", (p_existing_ean,)
    ).fetchone()
    assert existing_row["ean"] == "7891000100103"

    # `offers` table must not be modified by catalog sync.
    assert conn.execute("SELECT COUNT(*) FROM offers").fetchone()[0] == offers_before

    ref_row = conn.execute(
        """
        SELECT product_url, source, ean
        FROM catalog_reference
        WHERE supermarket_slug = 'savegnago'
        """
    ).fetchone()
    assert (
        ref_row["product_url"]
        == "https://www.savegnago.com.br/toalha-papel-cameratta-com-2-55-folhas/p"
    )
    assert ref_row["source"] == "sitemap_pdp"
    assert ref_row["ean"] == "7896104995594"

    # Second run should use sitemap cache and skip already-known PDP URLs.
    requested_urls.clear()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        report2 = await sync_savegnago_catalog(conn, settings, http_client=client)

    assert report2.pdp_fetched == 0
    assert not any(url.endswith("/sitemap.xml") for url in requested_urls)


async def test_sync_savegnago_catalog_respects_dry_run_and_limit(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Dry-run should not fetch PDPs or mutate tables, and limit should cap fetches."""
    _seed_savegnago_products(
        conn,
        [("Toalha de papel Cameratta 55 folhas com 2 rolos", "Cameratta", "un", None)],
    )

    sitemap_index_xml = (FIXTURES_DIR / "savegnago_sitemap_index.xml").read_text(encoding="utf-8")
    product_sitemap_xml = (FIXTURES_DIR / "savegnago_product_sitemap.xml").read_text(
        encoding="utf-8"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url.endswith("/sitemap.xml"):
            return httpx.Response(200, text=sitemap_index_xml)
        if url.endswith("/sitemap/product-0.xml"):
            return httpx.Response(200, text=product_sitemap_xml)
        if url.endswith("/sitemap/product-1.xml"):
            return httpx.Response(200, text="<urlset></urlset>")
        raise AssertionError(f"Dry run or limit=0 should not fetch PDP: {url}")

    settings = Settings(
        savegnago_sitemap_cache_path=tmp_path / "sitemap_cache.json",
        savegnago_pdp_min_delay_seconds=0.0,
        savegnago_pdp_max_delay_seconds=0.0,
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        dry_report = await sync_savegnago_catalog(
            conn, settings, dry_run=True, http_client=client
        )
        limit_report = await sync_savegnago_catalog(
            conn, settings, limit=0, http_client=client
        )

    assert dry_report.dry_run is True
    assert dry_report.sitemap_matched == 1
    assert dry_report.pdp_fetched == 0
    assert limit_report.pdp_fetched == 0
    assert conn.execute("SELECT COUNT(*) FROM catalog_reference").fetchone()[0] == 0


async def test_sync_savegnago_catalog_rejects_mismatched_pdp_but_keeps_reference(
    conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Reject applying mismatched PDP to `products` while still recording `catalog_reference`."""
    (p_kibon,) = _seed_savegnago_products(
        conn,
        [("Sorvete Kibon", "Kibon", "1,5L", None)],
    )
    sitemap_index_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex><sitemap><loc>https://www.savegnago.com.br/sitemap/product-0.xml</loc></sitemap></sitemapindex>
    """
    product_sitemap_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset><url><loc>https://www.savegnago.com.br/sorvete-kibon-mini-eskibon/p</loc></url></urlset>
    """
    pdp_html = """
    <html><body><script>
    __STATE__ = {
      "Product:kibon": {
        "productId": "999",
        "productName": "Sorvete Kibon Mini Eskibon Classico 135ML",
        "brand": "Kibon"
      },
      "Product:kibon.items.0": {
        "itemId": "888",
        "ean": "7891000100103",
        "measurementUnit": "un"
      }
    };
    </script></body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url.endswith("/sitemap.xml"):
            return httpx.Response(200, text=sitemap_index_xml)
        if url.endswith("/sitemap/product-0.xml"):
            return httpx.Response(200, text=product_sitemap_xml)
        if url.endswith("/sorvete-kibon-mini-eskibon/p"):
            return httpx.Response(200, text=pdp_html)
        raise AssertionError(f"Unexpected URL: {url}")

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        savegnago_sitemap_cache_path=tmp_path / "sitemap_cache.json",
        savegnago_pdp_min_delay_seconds=0.0,
        savegnago_pdp_max_delay_seconds=0.0,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        report = await sync_savegnago_catalog(conn, settings, http_client=client)

    assert report.pdp_fetched == 1
    assert report.pdp_rejected == 1
    assert report.reference_upserted == 1
    assert report.products_updated == 0

    row = conn.execute(
        "SELECT ean, enrichment_status FROM products WHERE id = ?",
        (p_kibon,),
    ).fetchone()
    assert row["ean"] is None
    assert row["enrichment_status"] == "pending"

    ref = conn.execute(
        "SELECT ean, name FROM catalog_reference WHERE ean = '7891000100103'"
    ).fetchone()
    assert ref is not None
    assert ref["name"] == "Sorvete Kibon Mini Eskibon Classico 135ML"
