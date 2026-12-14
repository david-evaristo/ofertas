"""Unit tests for the per-supermarket overview service."""

import sqlite3

import pytest

from app.persistence.database import connect, init_db
from app.services.supermarket_overview import (
    SupermarketOverview,
    global_overview,
    list_overviews,
)


@pytest.fixture
def conn() -> sqlite3.Connection:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


def _insert_supermarket(conn: sqlite3.Connection, slug: str, name: str) -> int:
    """Insert one supermarket and return its id."""
    row = conn.execute(
        """
        INSERT INTO supermarkets (slug, name, website, city)
        VALUES (?, ?, 'https://example.test', 'Sao Carlos')
        RETURNING id
        """,
        (slug, name),
    ).fetchone()
    return int(row["id"])


def _insert_store(conn: sqlite3.Connection, supermarket_id: int, region_key: str) -> None:
    """Insert one regional store for a supermarket."""
    conn.execute(
        "INSERT INTO stores (supermarket_id, name, city, region_key) VALUES (?, ?, ?, ?)",
        (supermarket_id, f"Store {region_key}", "Sao Carlos", region_key),
    )


def _insert_product(
    conn: sqlite3.Connection,
    supermarket_id: int,
    category_id: int,
    dedup_key: str,
) -> int:
    """Insert one product and return its id."""
    row = conn.execute(
        """
        INSERT INTO products (supermarket_id, name, unit, category_id, dedup_key)
        VALUES (?, ?, 'un', ?, ?)
        RETURNING id
        """,
        (supermarket_id, dedup_key.title(), category_id, dedup_key),
    ).fetchone()
    return int(row["id"])


def _insert_offer(
    conn: sqlite3.Connection,
    product_id: int,
    *,
    active: bool = True,
    content_hash: str,
) -> None:
    """Insert one offer for a product."""
    conn.execute(
        """
        INSERT INTO offers (product_id, current_price, is_active, source_url, content_hash)
        VALUES (?, 10.0, ?, 'https://example.test/offer', ?)
        """,
        (product_id, 1 if active else 0, content_hash),
    )


def _insert_run(
    conn: sqlite3.Connection,
    supermarket_id: int,
    *,
    started_at: str,
    status: str = "success",
    found: int = 0,
) -> int:
    """Insert a finished scrape run and return its id."""
    row = conn.execute(
        """
        INSERT INTO scrape_runs (
            supermarket_id, started_at, finished_at, status, items_found
        )
        VALUES (?, ?, ?, ?, ?)
        RETURNING id
        """,
        (supermarket_id, started_at, started_at, status, found),
    ).fetchone()
    return int(row["id"])


def test_list_overviews_reports_registered_slugs_with_zeroes(
    conn: sqlite3.Connection,
) -> None:
    """Include every registered collector even when the catalog is empty."""
    overviews = list_overviews(conn)

    assert [overview.slug for overview in overviews] == [
        "jauserve",
        "jauserve-physical",
        "savegnago",
        "savegnago-physical",
        "supertonin",
        "supertonin-physical",
    ]
    assert all(isinstance(overview, SupermarketOverview) for overview in overviews)
    assert all(overview.stores == 0 for overview in overviews)
    assert all(overview.products == 0 for overview in overviews)
    assert all(overview.last_run is None for overview in overviews)


def test_overview_counts_stores_products_categories_and_offers(
    conn: sqlite3.Connection,
) -> None:
    """Aggregate catalog totals for one supermarket."""
    supermarket_id = _insert_supermarket(conn, "savegnago", "Savegnago")
    _insert_store(conn, supermarket_id, "13563-150")
    _insert_store(conn, supermarket_id, "13563-151")
    conn.execute("INSERT INTO categories (name, slug) VALUES ('Bebidas', 'bebidas')")
    conn.execute("INSERT INTO categories (name, slug) VALUES ('Limpeza', 'limpeza')")
    drinks = _insert_product(conn, supermarket_id, 1, "refrigerante")
    cleaning = _insert_product(conn, supermarket_id, 2, "detergente")
    _insert_offer(conn, drinks, content_hash="drinks")
    _insert_offer(conn, cleaning, content_hash="cleaning")
    _insert_offer(conn, drinks, active=False, content_hash="drinks-old")
    conn.commit()

    overview = next(
        item for item in list_overviews(conn) if item.slug == "savegnago"
    )

    assert overview.name == "Savegnago"
    assert overview.stores == 2
    assert overview.categories == 2
    assert overview.products == 2
    assert overview.active_offers == 2


def test_overview_uses_latest_run_by_started_at_then_id(
    conn: sqlite3.Connection,
) -> None:
    """Select the newest run, breaking ties by id."""
    supermarket_id = _insert_supermarket(conn, "savegnago", "Savegnago")
    _insert_run(conn, supermarket_id, started_at="2026-12-10T10:00:00Z", found=1)
    latest = _insert_run(
        conn, supermarket_id, started_at="2026-12-11T10:00:00Z", found=2
    )
    tie = _insert_run(conn, supermarket_id, started_at="2026-12-11T10:00:00Z", found=3)
    conn.commit()

    overview = next(
        item for item in list_overviews(conn) if item.slug == "savegnago"
    )

    assert overview.last_run is not None
    assert overview.last_run.id == tie
    assert overview.last_run.id > latest
    assert overview.last_run.items_found == 3


def test_global_overview_totals_all_supermarkets(conn: sqlite3.Connection) -> None:
    """Sum the catalog across every supermarket for the synthetic `Todos` item."""
    savegnago = _insert_supermarket(conn, "savegnago", "Savegnago")
    jauserve = _insert_supermarket(conn, "jauserve", "Jau Serve")
    _insert_store(conn, savegnago, "13563-150")
    _insert_store(conn, jauserve, "13560-190")
    conn.execute("INSERT INTO categories (name, slug) VALUES ('Bebidas', 'bebidas')")
    first = _insert_product(conn, savegnago, 1, "refrigerante")
    second = _insert_product(conn, jauserve, 1, "suco")
    _insert_offer(conn, first, content_hash="first")
    _insert_offer(conn, second, content_hash="second")
    _insert_run(conn, savegnago, started_at="2026-12-11T10:00:00Z", found=1)
    last = _insert_run(conn, jauserve, started_at="2026-12-12T10:00:00Z", found=2)
    conn.commit()

    overview = global_overview(conn)

    assert overview.slug is None
    assert overview.name == "Todos"
    assert overview.stores == 2
    assert overview.categories == 1
    assert overview.products == 2
    assert overview.active_offers == 2
    assert overview.last_run is not None
    assert overview.last_run.id == last
    assert overview.active_products == 2
    assert overview.active_with_ean == 0
    assert overview.active_with_image == 0
    assert overview.active_standardized == 0
    assert overview.catalog_reference_count == 0


def test_overview_counts_enrichment_and_catalog_reference(conn: sqlite3.Connection) -> None:
    """Overview should report EAN, image, standardization, and catalog_reference totals."""
    sm_id = _insert_supermarket(conn, "savegnago", "Savegnago")
    conn.execute("INSERT INTO categories (name, slug) VALUES ('Bebidas', 'bebidas')")
    p1 = _insert_product(conn, sm_id, 1, "item-a")
    p2 = _insert_product(conn, sm_id, 1, "item-b")
    conn.execute(
        "UPDATE products SET ean = '7896104995594', image_url = 'https://img/a.jpg', "
        "brand = 'BrandA' WHERE id = ?",
        (p1,),
    )
    conn.execute(
        "UPDATE products SET image_url = '/api/media/jauserve/crop_b.jpg' WHERE id = ?",
        (p2,),
    )
    _insert_offer(conn, p1, content_hash="h1")
    _insert_offer(conn, p2, content_hash="h2")
    conn.execute(
        """
        INSERT INTO product_normalizations (
            product_id, source_hash, canonical_item, canonical_label
        ) VALUES (?, 'sh1', 'item', 'Item A')
        """,
        (p1,),
    )
    conn.execute(
        """
        INSERT INTO catalog_reference (supermarket_slug, name, dedup_key)
        VALUES ('savegnago', 'Item Ref', 'ref-1')
        """
    )
    conn.commit()

    overview = next(item for item in list_overviews(conn) if item.slug == "savegnago")
    assert overview.active_products == 2
    assert overview.active_ean_eligible == 2
    assert overview.active_with_ean == 1
    assert overview.active_with_image == 2
    assert overview.active_with_brand == 1
    assert overview.image_source_online == 1
    assert overview.image_source_crop == 1
    assert overview.active_standardized == 1
    assert overview.catalog_reference_count == 1

    # Add an unbranded kg item -> active_products increases, active_ean_eligible does not
    conn.execute(
        """
        INSERT INTO products (supermarket_id, name, brand, unit, category_id, dedup_key)
        VALUES (?, 'Banana Prata', NULL, 'kg', 1, 'banana-kg')
        """,
        (sm_id,),
    )
    p3 = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    _insert_offer(conn, p3, content_hash="h3")
    conn.commit()
    updated = next(item for item in list_overviews(conn) if item.slug == "savegnago")
    assert updated.active_products == 3
    assert updated.active_ean_eligible == 2
