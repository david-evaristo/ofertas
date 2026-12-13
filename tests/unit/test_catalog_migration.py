"""Unit tests for catalog reference import and product EAN/image backfill."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.domain.schemas import RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.normalizer import make_dedup_key
from app.services.catalog_migration import (
    backfill_products_from_reference,
    import_reference_catalog,
)
from app.services.ingestion import ingest_raw_offers


@pytest.fixture
def dest_conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory destination database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


def _create_legacy_source_db(path: Path) -> None:
    """Create a minimal source SQLite database mimicking `offers-extracao-site.db`."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE supermarkets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            website TEXT NOT NULL,
            city TEXT NOT NULL
        );
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            supermarket_id INTEGER NOT NULL,
            external_id TEXT,
            sku_id TEXT,
            ean TEXT,
            name TEXT NOT NULL,
            description TEXT,
            brand TEXT,
            unit TEXT NOT NULL DEFAULT 'un',
            image_url TEXT,
            category_id INTEGER,
            dedup_key TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO supermarkets (id, slug, name, website, city) "
        "VALUES (1, 'jauserve', 'Jau Serve', 'https://www.jauserve.com.br', 'Sao Carlos')"
    )
    conn.execute(
        "INSERT INTO supermarkets (id, slug, name, website, city) "
        "VALUES (2, 'supertonin', 'Super Tonin', 'https://www.supertonin.com.br', 'Sao Carlos')"
    )

    rows = [
        (
            1,
            "101",
            "7891991014762",
            "Cerveja American Lager Budweiser Long Neck 330ml",
            None,
            "un",
            "https://img.example.com/bud-330.jpg",
            make_dedup_key("Cerveja American Lager Budweiser Long Neck 330ml", None, "un"),
        ),
        (
            2,
            "202",
            "7891991014762",
            "Cerveja Budweiser 330 Ml Long Neck",
            None,
            "un",
            "https://img.example.com/bud-tonin.jpg",
            make_dedup_key("Cerveja Budweiser 330 Ml Long Neck", None, "un"),
        ),
        (
            1,
            "103",
            "7891991298421",
            "Cerveja Zero Alcool Budweiser Long Neck 330ml",
            None,
            "un",
            "https://img.example.com/bud-zero.jpg",
            make_dedup_key("Cerveja Zero Alcool Budweiser Long Neck 330ml", None, "un"),
        ),
        (
            2,
            "204",
            "7896086422217",
            "Feijao Emporio Sao Joao 1 Kg Preto",
            None,
            "un",
            "https://img.example.com/feijao-preto.jpg",
            make_dedup_key("Feijao Emporio Sao Joao 1 Kg Preto", None, "un"),
        ),
        (
            1,
            "105",
            "7896085086205",
            "Torrada Tradicional Adria Pacote 142g",
            None,
            "un",
            "https://img.example.com/torrada-trad.jpg",
            make_dedup_key("Torrada Tradicional Adria Pacote 142g", None, "un"),
        ),
        (
            1,
            "106",
            "7896085086212",
            "Torrada Integral Adria Pacote 142g",
            None,
            "un",
            "https://img.example.com/torrada-int.jpg",
            make_dedup_key("Torrada Integral Adria Pacote 142g", None, "un"),
        ),
        (
            1,
            "107",
            "7896045506064",
            "Cerveja Heineken Ultimate Ultra 350ml",
            None,
            "un",
            "https://img.example.com/heineken-site.jpg",
            make_dedup_key("Cerveja Heineken Ultimate Ultra 350ml", None, "un"),
        ),
        (
            1,
            "108",
            None,
            "Produto Sem Metadados",
            None,
            "un",
            None,
            make_dedup_key("Produto Sem Metadados", None, "un"),
        ),
    ]
    conn.executemany(
        """
        INSERT INTO products (
            supermarket_id, external_id, ean, name, brand, unit, image_url, dedup_key
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    conn.close()


def _seed_destination_products(conn: sqlite3.Connection) -> None:
    """Seed physical flyer products into the destination database."""
    sm_jau = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://jauservesupermercados.com.br", "Sao Carlos"
    )
    sm_sav = SupermarketRepository(conn).upsert(
        "savegnago", "Savegnago", "https://www.savegnago.com.br", "Sao Carlos"
    )
    store_jau = StoreRepository(conn).upsert(sm_jau, "store-1", "Jau Serve SC", "Sao Carlos")
    store_sav = StoreRepository(conn).upsert(sm_sav, "store-29", "Savegnago SC", "Sao Carlos")
    run_jau = ScrapeRunRepository(conn).start(sm_jau, store_jau)
    run_sav = ScrapeRunRepository(conn).start(sm_sav, store_sav)

    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="store-1",
                channel="physical",
                name="Cerveja Budweiser",
                brand="Budweiser",
                unit="LN 330ml",
                raw_current_price="4.99",
                source_url="https://jauserve.com.br/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="store-1",
                channel="physical",
                name="Torrada Adria Sabores",
                brand="Adria",
                unit="Pacote 142g",
                raw_current_price="5.49",
                source_url="https://jauserve.com.br/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="store-1",
                channel="physical",
                ean="7896045506064",
                image_url="https://images.openfoodfacts.org/existing.jpg",
                name="Cerveja Heineken Ultimate Ultra",
                brand="Heineken",
                unit="350ml",
                raw_current_price="5.99",
                source_url="https://jauserve.com.br/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="store-1",
                channel="physical",
                ean="7896045506064",
                name="Cerveja Heineken Ultra",
                brand="Heineken",
                unit="350ml",
                raw_current_price="5.99",
                source_url="https://jauserve.com.br/flyer.pdf",
            ),
        ],
        supermarket_slug="jauserve",
        store_region_key="store-1",
        supermarket_id=sm_jau,
        store_id=store_jau,
        run_id=run_jau,
        default_channel="physical",
    )
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="store-29",
                channel="physical",
                name="Feijao bolinha",
                brand="Emporio Sao Joao",
                unit="1kg",
                raw_current_price="7.99",
                source_url="https://savegnago.com.br/flyer.pdf",
            ),
        ],
        supermarket_slug="savegnago",
        store_region_key="store-29",
        supermarket_id=sm_sav,
        store_id=store_sav,
        run_id=run_sav,
        default_channel="physical",
    )
    conn.commit()


def test_import_reference_and_backfill_products(
    dest_conn: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Import reference catalog idempotently and apply 3-layer backfill safely."""
    source_db = tmp_path / "source.db"
    _create_legacy_source_db(source_db)
    _seed_destination_products(dest_conn)

    # Dry run does not write to catalog_reference or products.
    dry_import = import_reference_catalog(dest_conn, source_db, dry_run=True)
    assert dry_import.source_rows_read == 7
    assert dry_import.reference_upserted == 7
    assert dest_conn.execute("SELECT COUNT(*) FROM catalog_reference").fetchone()[0] == 0

    # Real import is idempotent.
    first_import = import_reference_catalog(dest_conn, source_db)
    second_import = import_reference_catalog(dest_conn, source_db)
    assert first_import.reference_upserted == 7
    assert second_import.reference_upserted == 7
    assert dest_conn.execute("SELECT COUNT(*) FROM catalog_reference").fetchone()[0] == 7

    # Dry-run backfill leaves products untouched.
    dry_backfill = backfill_products_from_reference(dest_conn, dry_run=True)
    assert dry_backfill.eans_added == 1
    assert dry_backfill.images_added == 3

    # Real backfill updates only missing fields and respects variant guards.
    report = backfill_products_from_reference(dest_conn)
    assert report.eans_added == 1
    assert report.images_added == 3
    assert report.matched_exact_ean == 1
    assert report.matched_strict_ean == 1
    assert report.matched_representative_image == 1

    # Strict EAN match with same EAN across two supermarkets, excluding Zero Alcool.
    bud = dest_conn.execute(
        "SELECT ean, image_url, enrichment_status FROM products WHERE name = 'Cerveja Budweiser'"
    ).fetchone()
    assert bud["ean"] == "7891991014762"
    assert bud["image_url"] == "https://img.example.com/bud-330.jpg"
    assert bud["enrichment_status"] == "matched"

    # Multi-flavor item gets representative image only, keeping EAN NULL.
    torrada = dest_conn.execute(
        "SELECT ean, image_url FROM products WHERE name = 'Torrada Adria Sabores'"
    ).fetchone()
    assert torrada["ean"] is None
    assert torrada["image_url"] == "https://img.example.com/torrada-trad.jpg"

    # Existing OFF image is preserved (not overwritten).
    heineken_existing = dest_conn.execute(
        "SELECT image_url FROM products WHERE name = 'Cerveja Heineken Ultimate Ultra'"
    ).fetchone()
    assert heineken_existing["image_url"] == "https://images.openfoodfacts.org/existing.jpg"

    # Product with existing EAN and NULL image gets image from exact_ean layer.
    heineken_img = dest_conn.execute(
        "SELECT image_url FROM products WHERE name = 'Cerveja Heineken Ultra'"
    ).fetchone()
    assert heineken_img["image_url"] == "https://img.example.com/heineken-site.jpg"

    # Variant guard blocks Feijao bolinha from matching Feijao preto.
    feijao = dest_conn.execute(
        "SELECT ean, image_url FROM products WHERE name = 'Feijao bolinha'"
    ).fetchone()
    assert feijao["ean"] is None
    assert feijao["image_url"] is None
