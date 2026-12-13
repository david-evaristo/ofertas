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
    revalidate_enriched_products,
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


def test_revalidate_enriched_products_cleans_invalid_matches_and_preserves_local_media(
    conn: sqlite3.Connection,
) -> None:
    """Reset invalid matched products while preserving `/api/media/...` and valid matches."""
    sm_id = SupermarketRepository(conn).upsert("savegnago", "Savegnago", "https://sav.test", "SC")
    store_id = StoreRepository(conn).upsert(sm_id, "s1", "Sav SC", "SC")
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="s1",
                channel="physical",
                name="Arroz Camil Tipo 1 5kg",
                brand="Camil",
                unit="5kg",
                ean="7896104995594",
                image_url="https://sav.test/arroz.jpg",
                raw_current_price="25.90",
                source_url="https://sav.test/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="s1",
                channel="physical",
                name="Sorvete Kibon",
                brand="Kibon",
                unit="1,5L",
                ean="7891000100103",
                image_url="https://sav.test/mini-eskibon.jpg",
                raw_current_price="19.90",
                source_url="https://sav.test/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="s1",
                channel="physical",
                name="Panettone Casa Suica frutas ou gotas de chocolate",
                brand="Casa Suica",
                unit="400g",
                ean="7896000111111",
                image_url="/api/media/savegnago/panettone.png",
                raw_current_price="14.90",
                source_url="https://sav.test/flyer.pdf",
            ),
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="s1",
                channel="physical",
                name="Cesta de Natal Master",
                brand="Savegnago",
                unit="un",
                ean=None,
                raw_current_price="99.90",
                source_url="https://sav.test/flyer.pdf",
            ),
        ],
        supermarket_slug="savegnago",
        store_region_key="s1",
        supermarket_id=sm_id,
        store_id=store_id,
        run_id=run_id,
        default_channel="physical",
    )
    conn.execute(
        "UPDATE products SET ean = '00014403' WHERE name = 'Cesta de Natal Master'"
    )
    cesta_id = int(
        conn.execute(
            "SELECT id FROM products WHERE name = 'Cesta de Natal Master'"
        ).fetchone()[0]
    )
    conn.execute(
        "UPDATE products SET enrichment_status = 'matched' WHERE supermarket_id = ?",
        (sm_id,),
    )
    conn.execute(
        """
        INSERT INTO catalog_reference (
            supermarket_slug, ean, name, brand, unit, image_url, product_url, dedup_key, source
        ) VALUES
        ('savegnago', '7896104995594', 'Arroz Camil Tipo 1 5kg', 'Camil', '5kg',
         'https://sav.test/arroz.jpg', 'https://sav.test/arroz/p', 'ref-arroz', 'sitemap_pdp'),
        ('savegnago', '7891000100103', 'Sorvete Kibon Mini Eskibon Classico 135ML',
         'Kibon', 'un', 'https://sav.test/mini-eskibon.jpg',
         'https://sav.test/eskibon/p', 'ref-eskibon', 'sitemap_pdp')
        """
    )
    conn.commit()

    dry = revalidate_enriched_products(conn, supermarkets=["savegnago"], dry_run=True)
    assert dry.products_checked == 4
    assert dry.products_rejected == 3
    assert dry.images_cleared == 1

    kibon_before = conn.execute(
        "SELECT ean, enrichment_status FROM products WHERE name = 'Sorvete Kibon'"
    ).fetchone()
    assert kibon_before["ean"] == "7891000100103"
    assert kibon_before["enrichment_status"] == "matched"

    real = revalidate_enriched_products(conn, supermarkets=["savegnago"], dry_run=False)
    assert real.products_rejected == 3
    assert real.images_cleared == 1

    arroz = conn.execute(
        "SELECT ean, enrichment_status FROM products WHERE name = 'Arroz Camil Tipo 1 5kg'"
    ).fetchone()
    assert arroz["ean"] == "7896104995594"
    assert arroz["enrichment_status"] == "matched"

    kibon = conn.execute(
        "SELECT ean, image_url, enrichment_status FROM products WHERE name = 'Sorvete Kibon'"
    ).fetchone()
    assert kibon["ean"] is None
    assert kibon["image_url"] is None
    assert kibon["enrichment_status"] == "pending"

    panettone = conn.execute(
        """
        SELECT ean, image_url, enrichment_status
        FROM products
        WHERE name = 'Panettone Casa Suica frutas ou gotas de chocolate'
        """
    ).fetchone()
    assert panettone["ean"] is None
    assert panettone["image_url"] == "/api/media/savegnago/panettone.png"
    assert panettone["enrichment_status"] == "pending"

    cesta = conn.execute(
        "SELECT ean, enrichment_status FROM products WHERE id = ?",
        (cesta_id,),
    ).fetchone()
    assert cesta["ean"] is None
    assert cesta["enrichment_status"] == "pending"
