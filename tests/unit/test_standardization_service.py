"""Unit tests for active-product semantic standardization and caching."""

import sqlite3
from collections.abc import Sequence

import pytest

from app.config import Settings
from app.domain.schemas import RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import ScrapeRunRepository, StoreRepository, SupermarketRepository
from app.processing.product_normalizer import (
    NormalizedProductItem,
    ProductToNormalize,
    normalize_product_deterministic,
)
from app.services.ingestion import ingest_raw_offers
from app.services.standardization import standardize_active_products


class _FakeNormalizer:
    """Fake batch normalizer recording calls and returning deterministic overrides."""

    model_name = "fake-gemini"
    prompt_version = "match-v1"

    def __init__(self) -> None:
        self.calls = 0

    async def normalize_batch(
        self,
        products: Sequence[ProductToNormalize],
    ) -> list[NormalizedProductItem]:
        self.calls += 1
        return [normalize_product_deterministic(p) for p in products]


@pytest.fixture
def conn() -> sqlite3.Connection:
    """Create an in-memory SQLite database initialized with the full schema."""
    db = connect(":memory:")
    init_db(db)
    yield db
    db.close()


def test_standardize_active_products_caches_and_filters_by_supermarket(
    conn: sqlite3.Connection,
) -> None:
    """Standardize active products once, reuse cache, and respect supermarket filters."""
    sm_a = SupermarketRepository(conn).upsert("jauserve", "Jau Serve", "https://jau.test", "SC")
    sm_b = SupermarketRepository(conn).upsert("savegnago", "Savegnago", "https://sav.test", "SC")
    st_a = StoreRepository(conn).upsert(sm_a, "s1", "Jau SC", "SC")
    st_b = StoreRepository(conn).upsert(sm_b, "s2", "Sav SC", "SC")
    run_a = ScrapeRunRepository(conn).start(sm_a, st_a)
    run_b = ScrapeRunRepository(conn).start(sm_b, st_b)

    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="jauserve",
                store_region_key="s1",
                channel="physical",
                name="Arroz Solito Tipo 1 5kg",
                brand="Solito",
                unit="5kg",
                raw_current_price="23.99",
                source_url="https://jau.test/flyer.pdf",
            )
        ],
        supermarket_slug="jauserve",
        store_region_key="s1",
        supermarket_id=sm_a,
        store_id=st_a,
        run_id=run_a,
        default_channel="physical",
    )
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="s2",
                channel="physical",
                name="Arroz Broto Legal Tipo 1 5kg",
                brand="Broto Legal",
                unit="5kg",
                raw_current_price="24.99",
                source_url="https://sav.test/flyer.pdf",
            )
        ],
        supermarket_slug="savegnago",
        store_region_key="s2",
        supermarket_id=sm_b,
        store_id=st_b,
        run_id=run_b,
        default_channel="physical",
    )
    conn.commit()

    fake = _FakeNormalizer()
    settings = Settings(_env_file=None, database_path=":memory:")  # type: ignore[call-arg]

    first = standardize_active_products(
        conn,
        settings,
        supermarkets=["jauserve"],
        use_llm=True,
        normalizer=fake,
    )
    assert first.products_total == 1
    assert first.llm_normalized == 1
    assert first.cache_hits == 0
    assert fake.calls == 1

    # Full run hits cache for jauserve and normalizes savegnago
    second = standardize_active_products(
        conn,
        settings,
        use_llm=True,
        normalizer=fake,
    )
    assert second.products_total == 2
    assert second.cache_hits == 1
    assert second.llm_normalized == 1
    assert fake.calls == 2
