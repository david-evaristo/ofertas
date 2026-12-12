"""Unit tests for the shared catalog statistics service."""

import sqlite3

import pytest

from app.persistence.database import connect, init_db
from app.services.catalog_stats import catalog_counts


@pytest.fixture
def conn() -> sqlite3.Connection:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


def test_catalog_counts_on_empty_database(conn: sqlite3.Connection) -> None:
    """Report zeros for every catalog table when nothing was collected."""
    assert catalog_counts(conn) == {
        "supermarkets": 0,
        "stores": 0,
        "categories": 0,
        "products": 0,
        "active_offers": 0,
    }


def test_catalog_counts_on_seeded_database(conn: sqlite3.Connection) -> None:
    """Count catalog rows and only active offers."""
    conn.execute(
        "INSERT INTO supermarkets (slug, name, website, city) VALUES (?, ?, ?, ?)",
        ("savegnago", "Savegnago", "https://example.test", "Sao Carlos"),
    )
    conn.execute(
        "INSERT INTO stores (supermarket_id, name, city, region_key) VALUES (1, ?, ?, ?)",
        ("Savegnago Sao Carlos", "Sao Carlos", "13563-150"),
    )
    conn.execute("INSERT INTO categories (name, slug) VALUES ('Bebidas', 'bebidas')")
    conn.execute(
        """
        INSERT INTO products (supermarket_id, name, unit, category_id, dedup_key)
        VALUES (1, 'Refrigerante', 'un', 1, 'refrigerante')
        """
    )
    conn.executemany(
        """
        INSERT INTO offers (
            product_id, current_price, is_active, source_url, content_hash
        )
        VALUES (1, ?, ?, 'https://example.test/offer', ?)
        """,
        [(5.0, 1, "active"), (4.0, 0, "inactive")],
    )
    conn.commit()

    assert catalog_counts(conn) == {
        "supermarkets": 1,
        "stores": 1,
        "categories": 1,
        "products": 1,
        "active_offers": 1,
    }
