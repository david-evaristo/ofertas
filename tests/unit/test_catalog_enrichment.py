"""Unit tests for deterministic online-catalog EAN and image enrichment."""

import sqlite3
from collections.abc import Iterator

import pytest

from app.domain.schemas import RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.catalog_enrichment import (
    CatalogMetadata,
    enrich_missing_eans_in_db,
    enrich_offers_from_online_catalog,
    load_online_catalog_metadata,
)
from app.processing.normalizer import make_dedup_key
from app.services.ingestion import ingest_raw_offers


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


def _offer(
    name: str,
    *,
    brand: str | None = None,
    unit: str | None = "un",
    ean: str | None = None,
    image_url: str | None = None,
) -> RawOffer:
    """Build a minimal physical `RawOffer` for enrichment tests."""
    return RawOffer(
        supermarket_slug="supertonin",
        channel="physical",
        name=name,
        brand=brand,
        unit=unit,
        ean=ean,
        image_url=image_url,
        raw_current_price="9.99",
        source_url="https://www.luiztonin.com.br/flyer.pdf",
    )


def test_enrich_matches_exact_dedup_key_and_unambiguous_measure_tokens() -> None:
    """Enrich EAN and image_url on exact dedup_key or unique token+measure match."""
    catalog = [
        CatalogMetadata(
            name="White Rice Type 1 5kg",
            brand="Brand A",
            dedup_key=make_dedup_key("White Rice Type 1 5kg", "Brand A", "5kg"),
            ean="7891111111111",
            image_url="https://img.example.com/rice.jpg",
        ),
        CatalogMetadata(
            name="Beer Heineken Can 473ml",
            brand=None,
            dedup_key=make_dedup_key("Beer Heineken Can 473ml", None, "un"),
            ean="7892222222222",
            image_url="https://img.example.com/heineken.jpg",
        ),
    ]

    offers = [
        _offer("White Rice Type 1 5kg", brand="Brand A", unit="5kg"),
        _offer("Heineken 473ml", brand="Heineken", unit="473ml"),
    ]
    enriched = enrich_offers_from_online_catalog(offers, catalog)

    assert enriched[0].ean == "7891111111111"
    assert enriched[0].image_url == "https://img.example.com/rice.jpg"
    assert enriched[1].ean == "7892222222222"
    assert enriched[1].image_url == "https://img.example.com/heineken.jpg"


def test_enrich_rejects_ambiguous_and_mismatched_measure_candidates() -> None:
    """Refuse ambiguous matches or different package sizes to avoid false positives."""
    catalog = [
        CatalogMetadata(
            name="Yogurt Brand X Strawberry 170g",
            brand=None,
            dedup_key=make_dedup_key("Yogurt Brand X Strawberry 170g", None, "un"),
            ean="7893333333333",
            image_url="https://img.example.com/yogurt-straw.jpg",
        ),
        CatalogMetadata(
            name="Yogurt Brand X Honey 170g",
            brand=None,
            dedup_key=make_dedup_key("Yogurt Brand X Honey 170g", None, "un"),
            ean="7894444444444",
            image_url="https://img.example.com/yogurt-honey.jpg",
        ),
        CatalogMetadata(
            name="Olive Oil Gallo 500ml",
            brand=None,
            dedup_key=make_dedup_key("Olive Oil Gallo 500ml", None, "un"),
            ean="7895555555555",
            image_url="https://img.example.com/oil-500.jpg",
        ),
    ]

    offers = [
        # Ambiguous: matches both Strawberry and Honey 170g
        _offer("Yogurt Brand X 170g", unit="170g"),
        # Different measure: 250ml vs 500ml
        _offer("Olive Oil Gallo 250ml", unit="250ml"),
    ]
    enriched = enrich_offers_from_online_catalog(offers, catalog)

    assert enriched[0].ean is None
    assert enriched[0].image_url is None
    assert enriched[1].ean is None
    assert enriched[1].image_url is None


def test_load_online_catalog_metadata_filters_to_online_channel(conn: sqlite3.Connection) -> None:
    """Load only products with active or historical `online` channel offers."""
    sm_id = SupermarketRepository(conn).upsert(
        "supertonin",
        "Super Tonin",
        "https://www.supertonin.com.br",
        "Sao Carlos",
    )
    store_id = StoreRepository(conn).upsert(sm_id, "cd-8", "Super Tonin Sao Carlos", "Sao Carlos")
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="supertonin",
                store_region_key="cd-8",
                channel="online",
                external_id="on-1",
                ean="7890000000001",
                image_url="https://img.example.com/on1.jpg",
                name="Online Milk 1L",
                unit="1L",
                raw_current_price="5.49",
                source_url="https://www.supertonin.com.br/p/1",
            ),
            RawOffer(
                supermarket_slug="supertonin",
                store_region_keys=[],
                channel="physical",
                ean="7890000000002",
                name="Physical Only Bread",
                unit="un",
                raw_current_price="8.99",
                source_url="https://www.luiztonin.com.br/flyer.pdf",
            ),
        ],
        supermarket_slug="supertonin",
        store_region_key="cd-8",
        supermarket_id=sm_id,
        store_id=store_id,
        run_id=run_id,
        default_channel="online",
    )
    conn.commit()

    catalog = load_online_catalog_metadata(conn, sm_id)
    assert [entry.name for entry in catalog] == ["Online Milk 1L"]


def test_load_online_catalog_metadata_across_all_supermarkets_and_backfill(
    conn: sqlite3.Connection,
) -> None:
    """Share known EANs across supermarkets when cross-supermarket backfill runs."""
    sm_a = SupermarketRepository(conn).upsert(
        "savegnago", "Savegnago", "https://www.savegnago.com.br", "Sao Carlos"
    )
    sm_b = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "Sao Carlos"
    )
    store_a = StoreRepository(conn).upsert(sm_a, "13563-150", "Savegnago SC", "Sao Carlos")
    store_b = StoreRepository(conn).upsert(sm_b, "13560-190", "Jau Serve SC", "Sao Carlos")
    run_a = ScrapeRunRepository(conn).start(sm_a, store_a)
    run_b = ScrapeRunRepository(conn).start(sm_b, store_b)

    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="13563-150",
                channel="online",
                external_id="sg-1",
                ean="7891000100103",
                name="Nescau Achocolatado 900g",
                brand="Nescau",
                unit="900g",
                raw_current_price="24.90",
                source_url="https://www.savegnago.com.br/p/1",
            )
        ],
        supermarket_slug="savegnago",
        store_region_key="13563-150",
        supermarket_id=sm_a,
        store_id=store_a,
        run_id=run_a,
        default_channel="online",
    )
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="13560-190",
                channel="physical",
                name="Achocolatado Nescau 900g",
                brand="Nescau",
                unit="900g",
                raw_current_price="23.99",
                source_url="https://www.jauserve.com.br/flyer.pdf",
            )
        ],
        supermarket_slug="jauserve",
        store_region_key="13560-190",
        supermarket_id=sm_b,
        store_id=store_b,
        run_id=run_b,
        default_channel="physical",
    )
    conn.commit()

    all_catalog = load_online_catalog_metadata(conn, sm_b, include_all_supermarkets=True)
    assert len(all_catalog) == 1
    assert all_catalog[0].ean == "7891000100103"

    updated = enrich_missing_eans_in_db(conn)
    assert updated == 1
    row = conn.execute(
        "SELECT ean FROM products WHERE supermarket_id = ?",
        (sm_b,),
    ).fetchone()
    assert row["ean"] == "7891000100103"
