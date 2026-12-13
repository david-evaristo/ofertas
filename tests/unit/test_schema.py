"""Unit tests for schema initialization, constraints, and settings defaults."""

import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.domain.schemas import OfferIn
from app.persistence.database import connect, get_connection, init_db


def test_init_db_creates_expected_tables() -> None:
    """Create every table declared in the DDL schema."""
    conn = connect(":memory:")
    init_db(conn)

    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
    ).fetchall()
    tables = {row["name"] for row in rows}

    assert tables == {
        "supermarkets",
        "stores",
        "categories",
        "products",
        "offers",
        "offer_stores",
        "price_history",
        "scrape_runs",
        "scrape_extractions",
        "product_normalizations",
        "comparison_groups",
        "comparison_group_members",
    }
    conn.close()


def test_database_enforces_foreign_keys_and_uniqueness() -> None:
    """Reject duplicate slugs, duplicate external IDs, and orphan products."""
    conn = connect(":memory:")
    init_db(conn)

    conn.execute(
        "INSERT INTO supermarkets (slug, name, website, city) VALUES (?, ?, ?, ?)",
        ("savegnago", "Savegnago", "https://www.savegnago.com.br", "São Carlos"),
    )
    supermarket_id = conn.execute(
        "SELECT id FROM supermarkets WHERE slug = 'savegnago'"
    ).fetchone()["id"]

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO supermarkets (slug, name, website, city) VALUES (?, ?, ?, ?)",
            ("savegnago", "Other Store", "https://example.com", "São Carlos"),
        )

    conn.execute(
        """
        INSERT INTO products (supermarket_id, external_id, name, dedup_key)
        VALUES (?, ?, ?, ?)
        """,
        (supermarket_id, "164076", "Air Fryer Mondial", "hash-1"),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO products (supermarket_id, external_id, name, dedup_key)
            VALUES (?, ?, ?, ?)
            """,
            (supermarket_id, "164076", "Air Fryer Mondial Duplicate", "hash-2"),
        )

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO products (supermarket_id, external_id, name, dedup_key)
            VALUES (?, ?, ?, ?)
            """,
            (9999, "100", "Orphan Product", "hash-orphan"),
        )

    conn.close()


def test_file_database_context_manager(tmp_path: Path) -> None:
    """Commit on success and keep the file usable across separate connections."""
    db_file = tmp_path / "subdir" / "test.db"
    with get_connection(db_file) as conn:
        init_db(conn)
        conn.execute(
            "INSERT INTO categories (name, slug) VALUES (?, ?)",
            ("Produce", "produce"),
        )

    with get_connection(db_file) as conn:
        row = conn.execute("SELECT name, slug FROM categories").fetchone()
        assert row["name"] == "Produce"
        assert row["slug"] == "produce"


def test_offer_in_validation_and_previous_price_sanitization() -> None:
    """Discard a lower previous price and reject a zero current price."""
    offer = OfferIn(
        supermarket_slug="savegnago",
        external_id="163968",
        name="American Lettuce 200g",
        dedup_key="abcdef123456",
        current_price=Decimal("3.99"),
        previous_price=Decimal("2.50"),
        source_url="https://www.savegnago.com.br/lettuce/p",
        content_hash="hash123456",
    )
    assert offer.previous_price is None

    with pytest.raises(ValidationError):
        OfferIn(
            supermarket_slug="savegnago",
            name="Invalid Product",
            dedup_key="abcdef123456",
            current_price=Decimal("0"),
            source_url="https://www.savegnago.com.br/x/p",
            content_hash="hash123456",
        )


def test_settings_defaults() -> None:
    """Expose coherent defaults for the CEP and scraper delays."""
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.savegnago_cep == "13563-150"
    assert settings.scraper_min_delay_seconds <= settings.scraper_max_delay_seconds
    assert settings.jauserve_store_numbers == ["06", "07", "09", "10", "13", "18", "22", "32"]
    assert settings.flyer_dpi == 180
    assert settings.flyer_bands_per_page == 3
    assert settings.flyer_overlap_ratio == 0.15


def test_init_db_migrates_legacy_offers_columns() -> None:
    """Add new offer columns when initializing over an older offers table."""
    conn = connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE supermarkets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            website TEXT NOT NULL,
            city TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        CREATE TABLE stores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            supermarket_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            city TEXT NOT NULL,
            region_key TEXT NOT NULL
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE
        );
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            supermarket_id INTEGER NOT NULL,
            external_id TEXT,
            sku_id TEXT,
            ean TEXT,
            name TEXT NOT NULL,
            category_id INTEGER,
            dedup_key TEXT NOT NULL
        );
        CREATE TABLE offers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            store_id INTEGER,
            current_price REAL NOT NULL,
            previous_price REAL,
            discount_pct REAL,
            valid_from TEXT,
            valid_until TEXT,
            campaign_tags TEXT NOT NULL DEFAULT '[]',
            is_active INTEGER NOT NULL DEFAULT 1,
            source_url TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            collected_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        """
    )
    init_db(conn)
    columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(offers)").fetchall()}
    assert {
        "channel",
        "campaign_key",
        "store_scope",
        "club_price",
        "club_type",
        "requires_membership",
        "limit_per_customer",
        "confidence",
        "needs_review",
        "review_reason",
    }.issubset(columns)
    conn.close()
