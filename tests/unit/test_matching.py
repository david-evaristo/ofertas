"""Unit tests for product normalization and 3-level comparison grouping."""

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
from app.services.matching import rebuild_comparisons


class _FakeNormalizer:
    """Deterministic fake normalizer simulating Gemini batch normalization."""

    model_name = "fake-gemini"
    prompt_version = "match-v1"

    def __init__(self, mapping: dict[str, tuple[str, str, str | None, str | None, float]]) -> None:
        self._mapping = mapping
        self.calls = 0

    async def normalize_batch(
        self,
        products: Sequence[ProductToNormalize],
    ) -> list[NormalizedProductItem]:
        self.calls += 1
        results: list[NormalizedProductItem] = []
        for prod in products:
            fallback = normalize_product_deterministic(prod)
            override = self._mapping.get(prod.name)
            if override is None:
                results.append(fallback)
                continue
            item_slug, label, brand, category, confidence = override
            results.append(
                NormalizedProductItem(
                    product_id=prod.product_id,
                    canonical_item=item_slug,
                    canonical_label=label,
                    canonical_brand=brand,
                    canonical_category=category,
                    base_unit=fallback.base_unit,
                    base_quantity=fallback.base_quantity,
                    confidence=confidence,
                )
            )
        return results


@pytest.fixture
def conn() -> sqlite3.Connection:
    """Create an in-memory SQLite database initialized with the full schema."""
    db = connect(":memory:")
    init_db(db)
    yield db
    db.close()


def _seed_offers(conn: sqlite3.Connection, slug: str, items: list[dict[str, object]]) -> None:
    sm_id = SupermarketRepository(conn).upsert(slug, slug.title(), f"https://{slug}.com.br", "SC")
    store_id = StoreRepository(conn).upsert(sm_id, "store-1", f"{slug} SC", "SC")
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)
    raw_offers = [
        RawOffer(
            supermarket_slug=slug,
            store_region_key="store-1",
            channel="physical",
            ean=item.get("ean"),  # type: ignore[arg-type]
            name=str(item["name"]),
            brand=item.get("brand"),  # type: ignore[arg-type]
            unit=str(item["unit"]),
            raw_current_price=str(item["price"]),
            raw_club_price=item.get("club_price"),  # type: ignore[arg-type]
            requires_membership=bool(item.get("requires_membership", False)),
            source_url=f"https://{slug}.com.br/flyer.pdf",
        )
        for item in items
    ]
    ingest_raw_offers(
        conn,
        raw_offers,
        supermarket_slug=slug,
        store_region_key="store-1",
        supermarket_id=sm_id,
        store_id=store_id,
        run_id=run_id,
        default_channel="physical",
    )


def test_deterministic_normalizer_strips_packaging_and_measures() -> None:
    """Strip brand, measure, and packaging words in deterministic mode."""
    item = normalize_product_deterministic(
        ProductToNormalize(
            product_id=1,
            name="Azeite de Oliva Extra Virgem Andorinha Vidro 250ml",
            brand="Andorinha",
            unit="250ml",
            category_name=None,
        )
    )
    assert item.canonical_item == "azeite-de-oliva-extra-virgem"
    assert item.canonical_brand == "Andorinha"
    assert item.base_unit == "l"
    assert item.base_quantity == pytest.approx(0.25)


def test_rebuild_comparisons_builds_three_levels_and_uses_cache(
    conn: sqlite3.Connection,
) -> None:
    """Build exact, same_brand, and equivalent groups while caching normalizations."""
    _seed_offers(
        conn,
        "jauserve",
        [
            {
                "name": "Cerveja Heineken Lata 350ml",
                "brand": "Heineken",
                "unit": "350ml",
                "price": "4.99",
                "ean": "7891234567895",
            },
            {
                "name": "Lava Roupas em Po Omo 720g",
                "brand": "Omo",
                "unit": "720g",
                "price": "16.99",
                "club_price": "13.99",
            },
            {
                "name": "Arroz Solito Tipo 1 Pacote 5kg",
                "brand": "Solito",
                "unit": "5kg",
                "price": "23.99",
                "club_price": "19.90",
            },
        ],
    )
    _seed_offers(
        conn,
        "savegnago",
        [
            {
                "name": "Cerveja Heineken 350ml",
                "brand": "Heineken",
                "unit": "350ml",
                "price": "4.79",
                "ean": "7891234567895",
            },
        ],
    )
    _seed_offers(
        conn,
        "supertonin",
        [
            {
                "name": "Detergente em Po Omo Caixa 1,4 kg",
                "brand": "Omo",
                "unit": "1,4kg",
                "price": "18.99",
                "requires_membership": True,
            },
            {
                "name": "Arroz Broto Legal 5kg",
                "brand": "Broto Legal",
                "unit": "5kg",
                "price": "24.99",
                "requires_membership": True,
            },
        ],
    )
    conn.commit()

    fake = _FakeNormalizer(
        {
            "Lava Roupas em Po Omo 720g": (
                "lava-roupas-em-po",
                "Lava Roupas em Po",
                "Omo",
                "Limpeza",
                0.95,
            ),
            "Detergente em Po Omo Caixa 1,4 kg": (
                "lava-roupas-em-po",
                "Lava Roupas em Po",
                "Omo",
                "Limpeza",
                0.95,
            ),
            "Arroz Solito Tipo 1 Pacote 5kg": (
                "arroz-branco-tipo-1",
                "Arroz Branco Tipo 1",
                "Solito",
                "Mercearia",
                0.95,
            ),
            "Arroz Broto Legal 5kg": (
                "arroz-branco-tipo-1",
                "Arroz Branco Tipo 1",
                "Broto Legal",
                "Mercearia",
                0.95,
            ),
        }
    )
    settings = Settings(database_path=":memory:", matching_min_confidence=0.75)

    first = rebuild_comparisons(conn, settings, use_llm=True, normalizer=fake)
    assert first.products_total == 6
    assert first.llm_normalized == 6
    assert first.cache_hits == 0
    assert first.exact_groups == 1
    assert first.same_brand_groups == 1
    assert first.equivalent_groups == 1
    assert fake.calls == 1

    # Second run should hit cache and skip LLM
    second = rebuild_comparisons(conn, settings, use_llm=True, normalizer=fake)
    assert second.cache_hits == 6
    assert second.llm_normalized == 0
    assert fake.calls == 1
