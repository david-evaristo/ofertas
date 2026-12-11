import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.domain.schemas import OfferIn
from app.persistence.database import connect, get_connection, init_db


def test_init_db_creates_expected_tables() -> None:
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
        "price_history",
        "scrape_runs",
    }
    conn.close()


def test_database_enforces_foreign_keys_and_uniqueness() -> None:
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
            ("savegnago", "Outro", "https://exemplo.com", "São Carlos"),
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
            (supermarket_id, "164076", "Air Fryer Mondial Repetida", "hash-2"),
        )

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO products (supermarket_id, external_id, name, dedup_key)
            VALUES (?, ?, ?, ?)
            """,
            (9999, "100", "Produto Órfão", "hash-orfao"),
        )

    conn.close()


def test_file_database_context_manager(tmp_path: Path) -> None:
    db_file = tmp_path / "subdir" / "test.db"
    with get_connection(db_file) as conn:
        init_db(conn)
        conn.execute(
            "INSERT INTO categories (name, slug) VALUES (?, ?)",
            ("Hortifruti", "hortifruti"),
        )

    with get_connection(db_file) as conn:
        row = conn.execute("SELECT name, slug FROM categories").fetchone()
        assert row["name"] == "Hortifruti"
        assert row["slug"] == "hortifruti"


def test_offer_in_validation_and_previous_price_sanitization() -> None:
    offer = OfferIn(
        supermarket_slug="savegnago",
        external_id="163968",
        name="Alface Americana 200g",
        dedup_key="abcdef123456",
        current_price=Decimal("3.99"),
        previous_price=Decimal("2.50"),
        source_url="https://www.savegnago.com.br/alface/p",
        content_hash="hash123456",
    )
    assert offer.previous_price is None

    with pytest.raises(ValidationError):
        OfferIn(
            supermarket_slug="savegnago",
            name="Produto Inválido",
            dedup_key="abcdef123456",
            current_price=Decimal("0"),
            source_url="https://www.savegnago.com.br/x/p",
            content_hash="hash123456",
        )


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.savegnago_cep == "13563-150"
    assert settings.scraper_min_delay_seconds <= settings.scraper_max_delay_seconds
