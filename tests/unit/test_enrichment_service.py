"""Unit tests for active-product EAN/image enrichment (local DB + Open Food Facts)."""

import sqlite3
from collections.abc import Sequence

import pytest

from app.config import Settings
from app.domain.schemas import RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import ScrapeRunRepository, StoreRepository, SupermarketRepository
from app.services.enrichment import (
    ActiveProductToEnrich,
    LookupMatch,
    enrich_active_products,
    match_openfoodfacts_candidates,
)
from app.services.ingestion import ingest_raw_offers


class _FakeLookup:
    """Fake remote lookup returning preconfigured matches by product name."""

    def __init__(self, responses: dict[str, LookupMatch]) -> None:
        self._responses = responses
        self.queried_names: list[str] = []

    async def lookup_many(
        self,
        products: Sequence[ActiveProductToEnrich],
        *,
        on_progress: object = None,
        should_stop: object = None,
        offset: int = 0,
        total_overall: int | None = None,
    ) -> dict[int, LookupMatch]:
        out: dict[int, LookupMatch] = {}
        for prod in products:
            self.queried_names.append(prod.name)
            out[prod.product_id] = self._responses.get(prod.name, LookupMatch(status="not_found"))
        return out


@pytest.fixture
def conn() -> sqlite3.Connection:
    """Create an in-memory SQLite database initialized with the full schema."""
    db = connect(":memory:")
    init_db(db)
    yield db
    db.close()


def test_match_openfoodfacts_candidates_validates_brand_and_measure() -> None:
    """Accept unique brand+measure matches and reject mismatched weights or brands."""
    product = ActiveProductToEnrich(
        product_id=1,
        supermarket_id=1,
        supermarket_slug="jauserve",
        name="Achocolatado Nescau 900g",
        brand="Nescau",
        unit="900g",
        base_unit=None,
        base_quantity=None,
        ean=None,
        image_url=None,
    )
    wrong_size = {
        "code": "7891000100103",
        "product_name": "Nescau Achocolatado",
        "brands": "Nescau",
        "quantity": "350g",
        "image_front_url": "https://img.example.com/350.jpg",
    }
    assert match_openfoodfacts_candidates(product, [wrong_size]).status == "not_found"

    right_match = {
        "code": "7891000100103",
        "product_name": "Achocolatado Nescau",
        "brands": "Nestle, Nescau",
        "quantity": "900g",
        "image_front_url": "https://img.example.com/900.jpg",
    }
    result = match_openfoodfacts_candidates(product, [right_match])
    assert result.status == "matched"
    assert result.ean == "7891000100103"
    assert result.image_url == "https://img.example.com/900.jpg"


def test_enrich_active_products_uses_local_then_remote_and_caches_status(
    conn: sqlite3.Connection,
) -> None:
    """Enrich active products locally first, then remotely, and skip already attempted rows."""
    sm_a = SupermarketRepository(conn).upsert(
        "savegnago", "Savegnago", "https://www.savegnago.com.br", "SC"
    )
    sm_b = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "SC"
    )
    store_a = StoreRepository(conn).upsert(sm_a, "s1", "Savegnago SC", "SC")
    store_b = StoreRepository(conn).upsert(sm_b, "s2", "Jau Serve SC", "SC")
    run_a = ScrapeRunRepository(conn).start(sm_a, store_a)
    run_b = ScrapeRunRepository(conn).start(sm_b, store_b)

    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="s1",
                channel="online",
                external_id="sg-1",
                ean="7891000100103",
                image_url="https://img.example.com/nescau.jpg",
                name="Achocolatado Nescau 900g",
                brand="Nescau",
                unit="900g",
                raw_current_price="24.90",
                source_url="https://www.savegnago.com.br/p/1",
            )
        ],
        supermarket_slug="savegnago",
        store_region_key="s1",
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
                store_region_key="s2",
                channel="physical",
                name="Achocolatado Nescau 900g",
                brand="Nescau",
                unit="900g",
                raw_current_price="23.99",
                source_url="https://www.jauserve.com.br/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="s2",
                channel="physical",
                name="Azeite Gallo Extra Virgem 250ml",
                brand="Gallo",
                unit="250ml",
                raw_current_price="16.99",
                source_url="https://www.jauserve.com.br/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="s2",
                channel="physical",
                name="Contra File Bovino kg",
                brand=None,
                unit="kg",
                raw_current_price="44.99",
                source_url="https://www.jauserve.com.br/flyer.pdf",
            ),
        ],
        supermarket_slug="jauserve",
        store_region_key="s2",
        supermarket_id=sm_b,
        store_id=store_b,
        run_id=run_b,
        default_channel="physical",
    )
    conn.commit()

    fake_lookup = _FakeLookup(
        {
            "Azeite Gallo Extra Virgem 250ml": LookupMatch(
                status="matched",
                ean="5601001001003",
                image_url="https://off.example.com/gallo.jpg",
            )
        }
    )
    settings = Settings(_env_file=None, database_path=":memory:")  # type: ignore[call-arg]
    report = enrich_active_products(
        conn,
        settings,
        supermarkets=["jauserve"],
        lookup=fake_lookup,
    )

    assert report.active_products_checked == 3
    assert report.eans_added_local == 1
    assert report.eans_added_remote == 1
    assert report.images_added == 2
    assert report.skipped_no_brand == 1
    assert fake_lookup.queried_names == ["Azeite Gallo Extra Virgem 250ml"]

    # Second run finds 0 pending rows
    second = enrich_active_products(
        conn,
        settings,
        supermarkets=["jauserve"],
        lookup=fake_lookup,
    )
    assert second.active_products_checked == 0
