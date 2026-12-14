"""Integration tests for end-to-end ingestion, auditing, and the CLI."""

import json
import logging
import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

import app.cli as cli
from app.collectors.base import SupermarketCollector
from app.collectors.savegnago.parser import parse_products
from app.config import Settings
from app.domain.exceptions import CollectorError
from app.domain.schemas import RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.services.ingestion import IngestionReport, run_collection

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "savegnago_products.json"
SOURCE_URL = "https://www.savegnago.com.br/promocoes"
REGION_KEY = "13563-150"


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Provide settings pointing at an isolated database file."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_path=tmp_path / "offers.db",
        log_dir=tmp_path / "logs",
    )


@pytest.fixture
def raw_offers() -> list[RawOffer]:
    """Parse the real Savegnago fixture into raw offers."""
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return parse_products(
        payload,
        supermarket_slug="savegnago",
        store_region_key=REGION_KEY,
        source_url=SOURCE_URL,
    )


class JauServeStubCollector(SupermarketCollector):
    """Collector that returns prepared Jaú Serve offers for two store regions."""

    slug = "jauserve"

    def __init__(self, settings: Settings, offers: list[RawOffer]) -> None:
        """Store the offers the stub should return."""
        super().__init__(settings)
        self._offers = offers

    @property
    def base_url(self) -> str:
        """Return the Jaú Serve site root."""
        return "https://www.jauserve.com.br"

    async def collect(self) -> list[RawOffer]:
        """Return the prepared offers."""
        return list(self._offers)


class StubCollector(SupermarketCollector):
    """Collector that returns prepared offers without touching the network."""

    slug = "savegnago"

    def __init__(
        self,
        settings: Settings,
        offers: list[RawOffer] | None = None,
        error: Exception | None = None,
        complete: bool = True,
    ) -> None:
        """Store the offers, failure, and completion flag the stub should use."""
        super().__init__(settings)
        self._offers = offers or []
        self._error = error
        self.complete = complete

    @property
    def base_url(self) -> str:
        """Return the Savegnago site root."""
        return "https://www.savegnago.com.br"

    async def collect(self) -> list[RawOffer]:
        """Return the prepared offers or raise the prepared failure."""
        if self._error is not None:
            raise self._error
        return list(self._offers)


def count(conn: sqlite3.Connection, table: str) -> int:
    """Return the number of rows in a table."""
    return int(conn.execute(f"SELECT COUNT(*) AS total FROM {table}").fetchone()["total"])


async def test_run_collection_persists_fixture_and_audits(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_offers: list[RawOffer],
) -> None:
    """Persist a full collection and record a successful scrape run."""
    report = await run_stub_collection(conn, settings, raw_offers)

    assert report.status == "success"
    assert report.items_found == len(raw_offers)
    assert report.items_new == len(raw_offers)
    assert report.items_updated == 0
    assert report.items_deactivated == 0
    assert report.parse_errors == 0

    assert count(conn, "supermarkets") == 1
    assert count(conn, "stores") == 1
    assert count(conn, "products") == len(raw_offers)
    assert count(conn, "offers") == len(raw_offers)
    assert count(conn, "price_history") == len(raw_offers)
    assert count(conn, "scrape_runs") == 1

    supermarket = SupermarketRepository(conn).get_by_slug("savegnago")
    assert supermarket is not None
    store = StoreRepository(conn).get_by_region_key(supermarket.id, REGION_KEY)
    assert store is not None

    run = ScrapeRunRepository(conn).get(report.run_id)
    assert run is not None
    assert run.supermarket_slug == "savegnago"
    assert run.store_id == store.id
    assert run.status == "success"
    assert run.finished_at is not None
    assert run.items_found == len(raw_offers)
    assert run.items_new == len(raw_offers)
    assert run.items_updated == 0
    assert run.error is None


async def test_run_collection_persists_two_jauserve_stores(
    conn: sqlite3.Connection,
    settings: Settings,
) -> None:
    """Create one store per configured postcode and link offers to each one."""
    offers = [
        RawOffer(
            supermarket_slug="jauserve",
            store_region_key="13560-190",
            external_id="centro-1",
            name="Product Centro",
            raw_current_price="10.00",
            source_url="https://www.jauserve.com.br/centro-1.html",
        ),
        RawOffer(
            supermarket_slug="jauserve",
            store_region_key="13560-462",
            external_id="avenida-1",
            name="Product Avenida",
            raw_current_price="12.00",
            source_url="https://www.jauserve.com.br/avenida-1.html",
        ),
    ]
    collector = JauServeStubCollector(settings, offers)

    report = await run_collection(
        conn, "jauserve", settings=settings, collector=collector
    )

    assert report.status == "success"
    assert report.items_found == 2
    assert report.items_new == 2
    assert report.items_deactivated == 0

    supermarket = SupermarketRepository(conn).get_by_slug("jauserve")
    assert supermarket is not None
    assert supermarket.name == "Jau Serve"

    stores = StoreRepository(conn).list_by_supermarket(supermarket.id)
    assert {store.region_key for store in stores} == {"13560-190", "13560-462"}
    assert all("Jau Serve" in store.name for store in stores)

    rows = conn.execute(
        """
        SELECT p.external_id, s.region_key
        FROM offers o
        JOIN products p ON p.id = o.product_id
        JOIN stores s ON s.id = o.store_id
        WHERE o.is_active = 1
        """
    ).fetchall()
    assert {row["external_id"]: row["region_key"] for row in rows} == {
        "centro-1": "13560-190",
        "avenida-1": "13560-462",
    }

    runs = ScrapeRunRepository(conn).list_recent()
    assert len(runs) == 2
    assert {run.store_id for run in runs} == {store.id for store in stores}
    assert all(run.status == "success" for run in runs)


async def test_run_collection_is_idempotent(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_offers: list[RawOffer],
) -> None:
    """Repeated identical collections refresh offers without new rows."""
    first = await run_stub_collection(conn, settings, raw_offers)
    second = await run_stub_collection(conn, settings, raw_offers)

    assert second.run_id != first.run_id
    assert second.items_found == len(raw_offers)
    assert second.items_new == 0
    assert second.items_updated == len(raw_offers)
    assert second.items_deactivated == 0

    assert count(conn, "products") == len(raw_offers)
    assert count(conn, "offers") == len(raw_offers)
    assert count(conn, "price_history") == len(raw_offers)
    assert count(conn, "scrape_runs") == 2


async def test_rerun_preserves_enriched_brand_and_category(
    conn: sqlite3.Connection,
    settings: Settings,
) -> None:
    """A later poorer offer must not erase brand or a specific category."""
    rich = RawOffer(
        supermarket_slug="savegnago",
        store_region_key=REGION_KEY,
        external_id="7891000100103",
        name="Leite condensado 395g",
        brand="Moca",
        category_path=["Alimentos/Leite Condensado"],
        raw_current_price="5.99",
        source_url=SOURCE_URL,
    )
    poor = rich.model_copy(
        update={
            "brand": None,
            "category_path": ["Promocoes e Ofertas"],
        }
    )

    await run_stub_collection(conn, settings, [rich])
    await run_stub_collection(conn, settings, [poor])

    row = conn.execute(
        """
        SELECT p.brand, c.slug AS category_slug
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.external_id = ?
        """,
        ("7891000100103",),
    ).fetchone()
    assert row["brand"] == "Moca"
    assert row["category_slug"] == "leite-condensado"


async def test_price_change_creates_new_offer_and_history(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_offers: list[RawOffer],
) -> None:
    """A changed price replaces the active offer and records price history."""
    await run_stub_collection(conn, settings, raw_offers)

    changed = [
        raw.model_copy(update={"raw_current_price": Decimal("7.99")})
        if index == 0
        else raw
        for index, raw in enumerate(raw_offers)
    ]
    report = await run_stub_collection(conn, settings, changed)

    assert report.items_new == 0
    assert report.items_updated == len(raw_offers)
    assert count(conn, "offers") == len(raw_offers) + 1
    assert count(conn, "price_history") == len(raw_offers) + 1

    active = conn.execute(
        "SELECT COUNT(*) AS total FROM offers WHERE is_active = 1"
    ).fetchone()["total"]
    assert active == len(raw_offers)


async def test_missing_offers_are_deactivated(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_offers: list[RawOffer],
) -> None:
    """Offers absent from a run are deactivated within the store scope."""
    await run_stub_collection(conn, settings, raw_offers)

    report = await run_stub_collection(conn, settings, raw_offers[1:])

    assert report.items_found == len(raw_offers) - 1
    assert report.items_deactivated == 1
    active = conn.execute(
        "SELECT COUNT(*) AS total FROM offers WHERE is_active = 1"
    ).fetchone()["total"]
    assert active == len(raw_offers) - 1


async def test_incomplete_collection_skips_deactivation(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_offers: list[RawOffer],
) -> None:
    """A partial collection must keep existing offers active and report `partial`."""
    await run_stub_collection(conn, settings, raw_offers)

    collector = StubCollector(settings, offers=raw_offers[1:], complete=False)
    report = await run_collection(
        conn, "savegnago", settings=settings, collector=collector
    )

    assert report.status == "partial"
    assert report.items_deactivated == 0
    active = conn.execute(
        "SELECT COUNT(*) AS total FROM offers WHERE is_active = 1"
    ).fetchone()["total"]
    assert active == len(raw_offers)

    run = ScrapeRunRepository(conn).get(report.run_id)
    assert run is not None
    assert run.status == "partial"
    assert run.error == "incomplete collection; deactivation skipped"


async def test_incomplete_region_skips_deactivation_only_for_that_region(
    conn: sqlite3.Connection,
    settings: Settings,
) -> None:
    """Skip deactivation for a failed region while other regions stay complete."""
    offers = [
        RawOffer(
            supermarket_slug="jauserve",
            store_region_key="13560-190",
            external_id="centro-1",
            name="Product Centro",
            raw_current_price="10.00",
            source_url="https://www.jauserve.com.br/centro-1.html",
        ),
        RawOffer(
            supermarket_slug="jauserve",
            store_region_key="13560-462",
            external_id="avenida-1",
            name="Product Avenida",
            raw_current_price="12.00",
            source_url="https://www.jauserve.com.br/avenida-1.html",
        ),
        RawOffer(
            supermarket_slug="jauserve",
            store_region_key="13560-190",
            external_id="centro-stale",
            name="Stale Centro Product",
            raw_current_price="7.00",
            source_url="https://www.jauserve.com.br/centro-stale.html",
        ),
    ]
    await run_collection(
        conn,
        "jauserve",
        settings=settings,
        collector=JauServeStubCollector(settings, offers),
    )

    collector = JauServeStubCollector(settings, offers[:1])
    collector.incomplete_regions.add("13560-462")

    report = await run_collection(
        conn, "jauserve", settings=settings, collector=collector
    )

    assert report.status == "partial"
    assert report.items_found == 1
    assert report.items_deactivated == 1

    active = conn.execute(
        "SELECT p.external_id FROM offers o JOIN products p ON p.id = o.product_id "
        "WHERE o.is_active = 1"
    ).fetchall()
    assert {row["external_id"] for row in active} == {"centro-1", "avenida-1"}


async def test_invalid_offer_marks_run_partial(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_offers: list[RawOffer],
) -> None:
    """Skip a malformed raw offer and record a partial run."""
    invalid = RawOffer(
        supermarket_slug="savegnago",
        external_id="invalid",
        name="",
        raw_current_price="10.00",
        source_url=SOURCE_URL,
    )

    report = await run_stub_collection(conn, settings, [raw_offers[0], invalid])

    assert report.status == "partial"
    assert report.items_found == 2
    assert report.items_new == 1
    assert report.parse_errors == 1

    run = ScrapeRunRepository(conn).get(report.run_id)
    assert run is not None
    assert run.status == "partial"
    assert run.error is not None
    assert count(conn, "products") == 1


async def test_collector_failure_is_audited_and_reraised(
    conn: sqlite3.Connection,
    settings: Settings,
) -> None:
    """Record a failed scrape run, then propagate the collector error."""
    collector = StubCollector(settings, error=CollectorError("boom"))

    with pytest.raises(CollectorError, match="boom"):
        await run_collection(conn, "savegnago", settings=settings, collector=collector)

    assert count(conn, "scrape_runs") == 1
    run = ScrapeRunRepository(conn).list_recent()[0]
    assert run.status == "failed"
    assert run.error == "boom"
    assert run.finished_at is not None
    assert count(conn, "products") == 0


async def test_run_collection_logs_progress(
    conn: sqlite3.Connection,
    settings: Settings,
    raw_offers: list[RawOffer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Emit informative progress logs during collection and ingestion."""
    with caplog.at_level(logging.INFO, logger="app.services.ingestion"):
        await run_stub_collection(conn, settings, raw_offers)

    messages = [record.getMessage() for record in caplog.records]
    assert any("Starting collection for savegnago" in message for message in messages)
    assert any(
        f"Collected {len(raw_offers)} raw offers" in message for message in messages
    )
    assert any("Persisted" in message and "raw offers" in message for message in messages)
    assert any(
        "Ingestion finished for savegnago" in message and "status=success" in message
        for message in messages
    )


def test_scrape_run_repository_rejects_unknown_status(conn: sqlite3.Connection) -> None:
    """Refuse to close a scrape run with an unsupported status."""
    supermarket_id = SupermarketRepository(conn).upsert(
        slug="savegnago",
        name="Savegnago",
        website="https://www.savegnago.com.br",
        city="Sao Carlos",
    )
    runs = ScrapeRunRepository(conn)
    run_id = runs.start(supermarket_id)

    with pytest.raises(ValueError, match="Unsupported scrape run status"):
        runs.finish(run_id, status="done")  # type: ignore[arg-type]


def test_cli_init_db_and_status(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Initialize the database and report an empty catalog through the CLI."""
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    assert cli.main(["init-db"]) == 0
    assert settings.database_path.exists()

    assert cli.main(["status"]) == 0
    output = capsys.readouterr().out
    assert f"Database: {settings.database_path}" in output
    assert "0 supermarkets, 0 stores, 0 categories, 0 products, 0 active offers" in output
    assert "Scrape runs: none" in output


def test_cli_collect_json_prints_single_line(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Emit one JSON summary on stdout and keep logs on stderr."""
    async def fake_run_collection(
        conn: sqlite3.Connection,
        slug: str,
        *,
        settings: Settings,
    ) -> IngestionReport:
        return IngestionReport(
            supermarket_slug=slug,
            store_region_key="13563-150",
            run_id=42,
            status="success",
            items_found=312,
            items_new=5,
            items_updated=307,
            items_deactivated=1,
            parse_errors=3,
        )

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "run_collection", fake_run_collection)

    assert cli.main(["collect", "savegnago", "--json"]) == 0

    captured = capsys.readouterr()
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert {
        "slug": "savegnago",
        "status": "success",
        "items_found": 312,
        "items_new": 5,
        "items_updated": 307,
        "items_deactivated": 1,
        "parse_errors": 3,
        "run_id": 42,
    }.items() <= payload.items()
    assert payload["log_file"] is not None
    assert "Collection command started" not in captured.out
    assert "Collection command started" in captured.err


def test_cli_collect_json_keeps_failure_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Return exit code 1 for a partial run even in JSON mode."""
    async def fake_run_collection(
        conn: sqlite3.Connection,
        slug: str,
        *,
        settings: Settings,
    ) -> IngestionReport:
        return IngestionReport(
            supermarket_slug=slug,
            store_region_key=None,
            run_id=7,
            status="partial",
            items_found=10,
            items_new=0,
            items_updated=9,
            items_deactivated=0,
            parse_errors=1,
        )

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "run_collection", fake_run_collection)

    assert cli.main(["collect", "savegnago", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["status"] == "partial"


def test_cli_status_requires_initialized_database(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Report a missing database instead of creating an empty one."""
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    assert cli.main(["status"]) == 1
    assert not settings.database_path.exists()
    assert "Database not initialized" in capsys.readouterr().out


async def run_stub_collection(
    conn: sqlite3.Connection,
    settings: Settings,
    offers: list[RawOffer],
):
    """Run the collection pipeline with a stub collector returning offers."""
    return await run_collection(
        conn,
        "savegnago",
        settings=settings,
        collector=StubCollector(settings, offers=offers),
    )
