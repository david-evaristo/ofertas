"""Offline integration tests for Jaú Serve product detail page catalog synchronization."""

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
from app.services.jauserve_catalog_sync import sync_jauserve_catalog

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
REGION = "13560-190"
GOOD_URL = "https://www.jauserve.com.br/7891000065440.html"
MISMATCH_URL = "https://www.jauserve.com.br/7891000409794.html"
MISSING_URL = "https://www.jauserve.com.br/7896089011357.html"

MISMATCH_PDP_HTML = """
<div id="pdpMain" data-pid="7891000409794" itemscope>
  <div class="product-breadcrumb">
    <li class="breadcrumb-item"><a href="/a">Grocery</a></li>
    <li class="breadcrumb-item"><a href="/b">Beverages</a></li>
    <li class="breadcrumb-item"><a href="/c">Instant Coffee</a></li>
  </div>
  <h1 class="product-name">Instant Coffee 500g</h1>
  <div class="product-infos">
    <a href="/x?brand=Other%20Brand">Other Brand</a>
    <span class="product-id">EAN: 7896089011357</span>
  </div>
  <div class="primary-images">
    <img src="https://cdn.example.com/coffee.png" class="slide-img" alt="Instant Coffee 500g" />
  </div>
</div>
"""


@pytest.fixture()
def conn() -> sqlite3.Connection:
    """Create an in-memory SQLite database initialized with the full schema."""
    db = connect(":memory:")
    init_db(db)
    yield db
    db.close()


def _seed_online_products(
    conn: sqlite3.Connection,
    items: list[tuple[str, str]],
) -> None:
    """Seed active online Jaú Serve offers from `(external_id, name)` pairs."""
    sm_id = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "Sao Carlos"
    )
    store_id = StoreRepository(conn).upsert(sm_id, REGION, "Jau Serve", "Sao Carlos")
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key=REGION,
                external_id=external_id,
                name=name,
                category_path=["Promocoes e Ofertas"],
                raw_current_price="9.90",
                source_url=f"https://www.jauserve.com.br/{external_id}.html",
            )
            for external_id, name in items
        ],
        supermarket_slug="jauserve",
        store_region_key=REGION,
        supermarket_id=sm_id,
        store_id=store_id,
        run_id=run_id,
    )
    conn.commit()


def _settings() -> Settings:
    """Return Jaú Serve settings with deterministic PDP delays."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        jauserve_pdp_min_delay_seconds=0.0,
        jauserve_pdp_max_delay_seconds=0.0,
    )


def _handler(request: httpx.Request, requested: list[str]) -> httpx.Response:
    """Serve robots and PDP responses for the offline synchronization tests."""
    url = str(request.url)
    requested.append(url)
    if url.endswith("/robots.txt"):
        return httpx.Response(404)
    if url == GOOD_URL:
        return httpx.Response(
            200,
            text=(FIXTURES_DIR / "jauserve_pdp.html").read_text(encoding="utf-8"),
        )
    if url == MISMATCH_URL:
        return httpx.Response(200, text=MISMATCH_PDP_HTML)
    return httpx.Response(404)


async def test_sync_jauserve_catalog_fills_metadata_and_skips_known_urls(
    conn: sqlite3.Connection,
) -> None:
    """Apply matching PDPs, keep mismatches out, and reuse known URLs on the next run."""
    _seed_online_products(
        conn,
        [
            ("7891000065440", "Condensed Milk Sweetened Can 395g"),
            ("7891000409794", "Paper Towel 2 Rolls"),
            ("7896089011357", "Vacuum Coffee 500g"),
        ],
    )
    requested: list[str] = []

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: _handler(request, requested))
    ) as client:
        report = await sync_jauserve_catalog(conn, _settings(), http_client=client)

        assert report.products_checked == 3
        assert report.queued == 3
        assert report.pdp_fetched == 2
        assert report.pdp_failed == 1
        assert report.pdp_rejected == 1
        assert report.reference_upserted == 2
        assert report.products_updated == 1
        assert report.brand_added == 1
        assert report.ean_added == 1
        assert report.image_added == 1
        assert report.category_added == 1

        row = conn.execute(
            """
            SELECT p.ean, p.brand, p.image_url, c.name AS category_name, c.slug
            FROM products p
            LEFT JOIN categories c ON c.id = p.category_id
            WHERE p.external_id = '7891000065440'
            """
        ).fetchone()
        assert row is not None
        assert row["ean"] == "7891000065440"
        assert row["brand"] == "Sweet & Milk"
        assert row["image_url"] is not None
        assert row["category_name"] == "Condensed Milk"
        assert row["slug"] == "condensed-milk"

        untouched = conn.execute(
            "SELECT brand, ean FROM products WHERE external_id = '7891000409794'"
        ).fetchone()
        assert untouched["brand"] is None
        assert untouched["ean"] is None

        reference_urls = {
            str(item["product_url"])
            for item in conn.execute(
                "SELECT product_url FROM catalog_reference WHERE supermarket_slug = 'jauserve'"
            ).fetchall()
        }
        assert GOOD_URL in reference_urls
        assert MISMATCH_URL in reference_urls
        assert MISSING_URL not in reference_urls

        requested.clear()
        second = await sync_jauserve_catalog(conn, _settings(), http_client=client)

    assert second.products_checked == 2
    assert second.already_in_reference == 1
    assert second.queued == 1
    assert second.pdp_failed == 1
    assert second.products_updated == 0
    assert [url for url in requested if url.endswith(".html")] == [MISSING_URL]


async def test_sync_jauserve_catalog_dry_run_does_not_write(
    conn: sqlite3.Connection,
) -> None:
    """Report the queue without fetching pages or touching the database."""
    _seed_online_products(
        conn,
        [("7891000065440", "Condensed Milk Sweetened Can 395g")],
    )
    requested: list[str] = []

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: _handler(request, requested))
    ) as client:
        report = await sync_jauserve_catalog(
            conn,
            _settings(),
            dry_run=True,
            http_client=client,
        )

    assert report.dry_run is True
    assert report.products_checked == 1
    assert report.queued == 1
    assert report.pdp_fetched == 0
    assert requested == []
    assert (
        conn.execute("SELECT COUNT(*) FROM catalog_reference").fetchone()[0] == 0
    )
    row = conn.execute(
        "SELECT brand, ean FROM products WHERE external_id = '7891000065440'"
    ).fetchone()
    assert row["brand"] is None
    assert row["ean"] is None


async def test_sync_jauserve_catalog_respects_robots_txt(
    conn: sqlite3.Connection,
) -> None:
    """Skip product pages disallowed by `robots.txt`."""
    _seed_online_products(
        conn,
        [("7891000065440", "Condensed Milk Sweetened Can 395g")],
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Disallow the product page and fail any other request."""
        url = str(request.url)
        requested.append(url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /7891000065440.html\n")
        raise AssertionError(f"Unexpected URL requested: {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        report = await sync_jauserve_catalog(conn, _settings(), http_client=client)

    assert report.robots_skipped == 1
    assert report.pdp_fetched == 0
    assert report.products_updated == 0
    assert [url for url in requested if url.endswith(".html")] == []
