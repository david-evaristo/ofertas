"""Integration tests for catalog repositories and paginated queries."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.exceptions import PersistenceError
from app.domain.schemas import OfferIn, RawExtraction
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    CategoryRepository,
    OfferRepository,
    ProductRepository,
    ScrapeExtractionRepository,
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.normalizer import make_content_hash, make_dedup_key
from app.processing.prices import calculate_discount_pct

REGION_KEY = "13563-150"
SOURCE_URL = "https://www.savegnago.com.br/promocoes"
VALID_UNTIL = datetime(2027, 12, 11, 16, 46, 43, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def supermarket_id(conn: sqlite3.Connection) -> int:
    """Seed the Savegnago supermarket and its Sao Carlos store."""
    repo = SupermarketRepository(conn)
    return repo.upsert(
        slug="savegnago",
        name="Savegnago",
        website="https://www.savegnago.com.br",
        city="Sao Carlos",
    )


@pytest.fixture
def store_id(conn: sqlite3.Connection, supermarket_id: int) -> int:
    """Seed the monitored CEP-based store."""
    return StoreRepository(conn).upsert(
        supermarket_id=supermarket_id,
        region_key=REGION_KEY,
        name="Savegnago Sao Carlos",
        city="Sao Carlos",
    )


def make_offer(
    *,
    name: str = "Feijao carioca 1kg",
    external_id: str | None = "100",
    ean: str | None = None,
    brand: str | None = "Broto Legal",
    unit: str = "un",
    image_url: str | None = None,
    current_price: Decimal = Decimal("8.79"),
    previous_price: Decimal | None = Decimal("9.49"),
    category_name: str = "Feijao",
    category_slug: str = "feijao",
    campaign_tags: list[str] | None = None,
    valid_until: datetime | None = VALID_UNTIL,
    supermarket_slug: str = "savegnago",
    store_region_key: str | None = REGION_KEY,
) -> OfferIn:
    """Build a valid normalized offer with realistic defaults."""
    tags = ["Ofertas da Semana"] if campaign_tags is None else campaign_tags
    dedup_key = make_dedup_key(name, brand, unit)
    content_hash = make_content_hash(
        current_price, previous_price, None, valid_until, tags
    )
    return OfferIn(
        supermarket_slug=supermarket_slug,
        store_region_key=store_region_key,
        external_id=external_id,
        sku_id=f"sku-{external_id}" if external_id else None,
        ean=ean,
        name=name,
        description=None,
        brand=brand,
        unit=unit,
        image_url=image_url,
        category_name=category_name,
        category_slug=category_slug,
        dedup_key=dedup_key,
        current_price=current_price,
        previous_price=previous_price,
        discount_pct=calculate_discount_pct(current_price, previous_price),
        valid_from=None,
        valid_until=valid_until,
        campaign_tags=tags,
        source_url=SOURCE_URL,
        content_hash=content_hash,
    )


def count(conn: sqlite3.Connection, table: str) -> int:
    """Return the number of rows in a table."""
    return int(conn.execute(f"SELECT COUNT(*) AS total FROM {table}").fetchone()["total"])


def test_supermarket_store_and_category_upserts_are_idempotent(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Update existing rows instead of inserting duplicates."""
    supermarkets = SupermarketRepository(conn)
    stores = StoreRepository(conn)
    categories = CategoryRepository(conn)

    same_supermarket_id = supermarkets.upsert(
        slug="savegnago",
        name="Savegnago Updated",
        website="https://www.savegnago.com.br",
        city="Sao Carlos",
    )
    same_store_id = stores.upsert(
        supermarket_id=supermarket_id,
        region_key=REGION_KEY,
        name="Savegnago Centro",
        city="Sao Carlos",
    )
    first_category_id = categories.upsert("Feijao", "feijao")
    same_category_id = categories.upsert("Feijao Carioca", "feijao")

    assert same_supermarket_id == supermarket_id
    assert same_store_id == store_id
    assert first_category_id == same_category_id
    assert count(conn, "supermarkets") == 1
    assert count(conn, "stores") == 1
    assert count(conn, "categories") == 1

    assert supermarkets.get_by_slug("savegnago").name == "Savegnago Updated"  # type: ignore[union-attr]
    assert stores.get_by_region_key(supermarket_id, REGION_KEY).name == "Savegnago Centro"  # type: ignore[union-attr]
    assert categories.list_all()[0].name == "Feijao Carioca"


def test_upsert_offer_creates_product_offer_and_price_history(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Persist a new product, its active offer, and the initial price record."""
    products = ProductRepository(conn)

    result = products.upsert_offer(make_offer())

    assert result.product_created is True
    assert result.offer_created is True
    assert result.price_recorded is True
    assert count(conn, "products") == 1
    assert count(conn, "offers") == 1
    assert count(conn, "price_history") == 1

    product = products.get_product(result.product_id)
    assert product is not None
    assert product.name == "Feijao carioca 1kg"
    assert product.supermarket_id == supermarket_id
    assert product.category is not None
    assert product.category.slug == "feijao"
    assert product.active_offer is not None
    assert product.active_offer.store_id == store_id
    assert product.active_offer.current_price == Decimal("8.79")
    assert product.active_offer.discount_pct == Decimal("7.38")

    history = products.list_price_history(result.product_id)
    assert len(history) == 1
    assert history[0].current_price == Decimal("8.79")


def test_upsert_offer_same_content_only_refreshes_collected_at(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Refresh an unchanged offer without new rows or history."""
    products = ProductRepository(conn)
    offer = make_offer()
    first = products.upsert_offer(offer)
    conn.execute(
        "UPDATE offers SET collected_at = '2000-01-01T00:00:00Z' WHERE id = ?",
        (first.offer_id,),
    )

    second = products.upsert_offer(offer)

    assert second.product_id == first.product_id
    assert second.offer_id == first.offer_id
    assert second.product_created is False
    assert second.offer_created is False
    assert second.price_recorded is False
    assert count(conn, "offers") == 1
    assert count(conn, "price_history") == 1

    collected_at = conn.execute(
        "SELECT collected_at FROM offers WHERE id = ?", (first.offer_id,)
    ).fetchone()["collected_at"]
    assert collected_at != "2000-01-01T00:00:00Z"


def test_upsert_offer_changed_content_deactivates_previous_and_records_history(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Replace the active offer and append a price history row when content changes."""
    products = ProductRepository(conn)
    first = products.upsert_offer(make_offer())
    second = products.upsert_offer(
        make_offer(current_price=Decimal("8.49"), previous_price=Decimal("9.49"))
    )

    assert second.product_created is False
    assert second.offer_created is True
    assert second.price_recorded is True
    assert count(conn, "products") == 1
    assert count(conn, "offers") == 2
    assert count(conn, "price_history") == 2

    old_offer = conn.execute(
        "SELECT is_active FROM offers WHERE id = ?", (first.offer_id,)
    ).fetchone()
    new_offer = conn.execute(
        "SELECT is_active, current_price FROM offers WHERE id = ?", (second.offer_id,)
    ).fetchone()
    assert old_offer["is_active"] == 0
    assert new_offer["is_active"] == 1
    assert new_offer["current_price"] == pytest.approx(8.49)

    product = products.get_product(second.product_id)
    assert product is not None
    assert product.active_offer is not None
    assert product.active_offer.current_price == Decimal("8.49")

    history = products.list_price_history(second.product_id)
    assert [item.current_price for item in history] == [Decimal("8.49"), Decimal("8.79")]


def test_upsert_offer_deduplicates_by_key_without_external_id(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Keep one product when offers share the deduplication key."""
    products = ProductRepository(conn)
    first = products.upsert_offer(make_offer(external_id=None))
    second = products.upsert_offer(make_offer(external_id=None))

    assert first.product_id == second.product_id
    assert second.product_created is False
    assert count(conn, "products") == 1


def test_upsert_offer_updates_product_by_external_id(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Reuse the product when the external ID matches even if the name changes."""
    products = ProductRepository(conn)
    first = products.upsert_offer(make_offer(name="Feijao carioca 1kg"))
    second = products.upsert_offer(make_offer(name="Feijao carioca tipo 1 1kg"))

    assert first.product_id == second.product_id
    assert second.product_created is False
    assert count(conn, "products") == 1
    row = conn.execute(
        "SELECT name FROM products WHERE id = ?", (first.product_id,)
    ).fetchone()
    assert row["name"] == "Feijao carioca tipo 1 1kg"


def test_upsert_offer_preserves_enriched_brand_and_category(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Keep brand and specific category when a poorer offer arrives later."""
    products = ProductRepository(conn)
    rich = products.upsert_offer(
        make_offer(
            brand="Moca",
            category_name="Leite Condensado",
            category_slug="leite-condensado",
        )
    )
    poor = products.upsert_offer(
        make_offer(
            brand=None,
            category_name="Promocoes e Ofertas",
            category_slug="promocoes-e-ofertas",
        )
    )

    assert poor.product_id == rich.product_id
    row = conn.execute(
        """
        SELECT p.brand, c.slug AS category_slug
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.id = ?
        """,
        (rich.product_id,),
    ).fetchone()
    assert row["brand"] == "Moca"
    assert row["category_slug"] == "leite-condensado"


def test_upsert_offer_replaces_placeholder_category_with_specific_one(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Let a specific category replace the generic promotion bucket."""
    products = ProductRepository(conn)
    products.upsert_offer(
        make_offer(
            brand=None,
            category_name="Promocoes e Ofertas",
            category_slug="promocoes-e-ofertas",
        )
    )
    specific = products.upsert_offer(
        make_offer(
            brand="Moca",
            category_name="Leite Condensado",
            category_slug="leite-condensado",
        )
    )

    row = conn.execute(
        """
        SELECT p.brand, c.slug AS category_slug
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.id = ?
        """,
        (specific.product_id,),
    ).fetchone()
    assert row["brand"] == "Moca"
    assert row["category_slug"] == "leite-condensado"


def test_upsert_offer_requires_existing_supermarket_and_store(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Raise a persistence error for unknown supermarket or store."""
    products = ProductRepository(conn)

    with pytest.raises(PersistenceError):
        products.upsert_offer(make_offer(supermarket_slug="missing"))

    with pytest.raises(PersistenceError):
        products.upsert_offer(make_offer(store_region_key="00000-000"))


def test_deactivate_missing_offers_scopes_to_supermarket_and_store(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Deactivate absent offers while preserving seen products and other stores."""
    products = ProductRepository(conn)
    first = products.upsert_offer(make_offer(external_id="1", name="Product One"))
    products.upsert_offer(make_offer(external_id="2", name="Product Two"))

    other_store_id = StoreRepository(conn).upsert(
        supermarket_id=supermarket_id,
        region_key="13560-000",
        name="Savegnago Other",
        city="Sao Carlos",
    )
    third = products.upsert_offer(
        make_offer(external_id="3", name="Product Three", store_region_key="13560-000")
    )

    deactivated = products.deactivate_missing_offers(
        supermarket_id, store_id, [first.product_id]
    )

    assert deactivated == 1
    active = conn.execute(
        "SELECT product_id FROM offers WHERE is_active = 1 ORDER BY product_id"
    ).fetchall()
    assert {row["product_id"] for row in active} == {first.product_id, third.product_id}

    deactivated_all = products.deactivate_missing_offers(supermarket_id, store_id, [])
    assert deactivated_all == 1
    still_active = conn.execute(
        "SELECT product_id, store_id FROM offers WHERE is_active = 1"
    ).fetchall()
    assert [(row["product_id"], row["store_id"]) for row in still_active] == [
        (third.product_id, other_store_id)
    ]


def test_list_products_filters_and_pagination(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Apply search, category, supermarket, price, discount, and pagination filters."""
    products = ProductRepository(conn)
    products.upsert_offer(
        make_offer(
            name="Arroz Branco 5kg",
            external_id="10",
            brand="Camil",
            category_name="Graos",
            category_slug="graos",
            current_price=Decimal("20.00"),
            previous_price=Decimal("25.00"),
        )
    )
    products.upsert_offer(make_offer(external_id="11"))
    products.upsert_offer(
        make_offer(
            name="Leite Integral 1L",
            external_id="12",
            brand="Itambe",
            category_name="Laticinios",
            category_slug="laticinios",
            current_price=Decimal("5.00"),
            previous_price=None,
        )
    )

    other_id = SupermarketRepository(conn).upsert(
        slug="competitor",
        name="Competitor",
        website="https://example.com",
        city="Sao Carlos",
    )
    StoreRepository(conn).upsert(
        supermarket_id=other_id,
        region_key=REGION_KEY,
        name="Competitor Centro",
        city="Sao Carlos",
    )
    products.upsert_offer(
        make_offer(
            name="Acucar Refinado 1kg",
            external_id="20",
            brand="Uniao",
            category_name="Mercearia",
            category_slug="mercearia",
            current_price=Decimal("4.00"),
            previous_price=Decimal("5.00"),
            supermarket_slug="competitor",
        )
    )

    assert products.list_products(q="feijao").total == 1
    assert products.list_products(q="camil").total == 1
    assert products.list_products(category="graos").total == 1
    assert products.list_products(supermarket="competitor").total == 1
    assert products.list_products(min_price=Decimal("5.00"), max_price=Decimal("10.00")).total == 2
    assert products.list_products(only_discounted=True).total == 3

    page = products.list_products(
        supermarket="savegnago", limit=2, offset=1
    )
    assert page.total == 3
    assert page.limit == 2
    assert page.offset == 1
    assert [item.name for item in page.items] == [
        "Feijao carioca 1kg",
        "Leite Integral 1L",
    ]

    inactive = products.list_products(supermarket="competitor").items[0]
    assert inactive.active_offer is not None


def test_list_products_omits_products_without_active_offer(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Exclude products once all their offers are inactive."""
    products = ProductRepository(conn)
    result = products.upsert_offer(make_offer())
    products.deactivate_missing_offers(supermarket_id, store_id, [])

    assert products.list_products().total == 0
    assert products.get_product(result.product_id) is not None
    product = products.get_product(result.product_id)
    assert product is not None
    assert product.active_offer is None


def test_list_offers_filters_sorting_and_active_flag(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Filter offers and order them by discount or by price."""
    products = ProductRepository(conn)
    offers = OfferRepository(conn)
    first = products.upsert_offer(
        make_offer(
            name="Arroz Branco 5kg",
            external_id="10",
            brand="Camil",
            category_name="Graos",
            category_slug="graos",
            current_price=Decimal("20.00"),
            previous_price=Decimal("25.00"),
        )
    )
    products.upsert_offer(
        make_offer(
            name="Leite Integral 1L",
            external_id="12",
            brand="Itambe",
            category_name="Laticinios",
            category_slug="laticinios",
            current_price=Decimal("5.00"),
            previous_price=None,
        )
    )
    discounted = products.upsert_offer(make_offer())

    by_discount = offers.list_offers(sort="discount_desc")
    assert [item.product_name for item in by_discount.items] == [
        "Arroz Branco 5kg",
        "Feijao carioca 1kg",
        "Leite Integral 1L",
    ]

    by_price = offers.list_offers(sort="price_asc")
    assert [item.current_price for item in by_price.items] == [
        Decimal("5.00"),
        Decimal("8.79"),
        Decimal("20.00"),
    ]

    assert offers.list_offers(q="camil").total == 1
    assert offers.list_offers(category="laticinios").total == 1
    assert offers.list_offers(min_price=Decimal("8.00")).total == 2
    assert offers.list_offers(max_price=Decimal("5.00")).total == 1

    products.upsert_offer(make_offer(current_price=Decimal("8.49")))
    active_page = offers.list_offers()
    inactive_page = offers.list_offers(active=False)
    assert active_page.total == 3
    assert inactive_page.total == 1
    assert inactive_page.items[0].current_price == Decimal("8.79")
    assert inactive_page.items[0].id == discounted.offer_id
    assert first.offer_id != discounted.offer_id


def test_offer_repository_rejects_unsupported_sort(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Raise a value error for an unknown ordering key."""
    with pytest.raises(ValueError):
        OfferRepository(conn).list_offers(sort="unknown")  # type: ignore[arg-type]


def test_list_categories_with_offer_counts(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Count only active offers linked to each category."""
    products = ProductRepository(conn)
    products.upsert_offer(make_offer(external_id="1"))
    products.upsert_offer(
        make_offer(
            external_id="2",
            name="Arroz Branco 5kg",
            category_name="Graos",
            category_slug="graos",
        )
    )
    products.upsert_offer(
        make_offer(
            external_id="1",
            current_price=Decimal("8.49"),
        )
    )
    CategoryRepository(conn).upsert("Sem Ofertas", "sem-ofertas")

    categories = CategoryRepository(conn).list_with_offer_counts()
    counts = {category.slug: category.offer_count for category in categories}

    assert counts == {"feijao": 1, "graos": 1, "sem-ofertas": 0}


def test_list_with_offer_counts_only_comparable(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Restrict categories to those with an EAN shared by two or more supermarkets."""
    jau_id = SupermarketRepository(conn).upsert(
        slug="jauserve",
        name="Jau Serve",
        website="https://www.jauserve.com.br",
        city="Sao Carlos",
    )
    StoreRepository(conn).upsert(
        supermarket_id=jau_id,
        region_key="13560-190",
        name="Jau Serve Centro",
        city="Sao Carlos",
    )
    products = ProductRepository(conn)
    products.upsert_offer(
        make_offer(
            external_id="1",
            ean="7891000100103",
            category_name="Feijao",
            category_slug="feijao",
        )
    )
    products.upsert_offer(
        make_offer(
            external_id="2",
            ean="7891000100103",
            category_name="Feijao",
            category_slug="feijao",
            supermarket_slug="jauserve",
            store_region_key="13560-190",
        )
    )
    products.upsert_offer(
        make_offer(
            external_id="3",
            name="Arroz Branco 5kg",
            ean="7891000100110",
            category_name="Graos",
            category_slug="graos",
        )
    )
    CategoryRepository(conn).upsert("Sem Ofertas", "sem-ofertas")

    comparable = CategoryRepository(conn).list_with_offer_counts(only_comparable=True)
    counts = {category.slug: category.offer_count for category in comparable}

    assert counts == {"feijao": 2}
    assert (
        CategoryRepository(conn).list_with_offer_counts(
            only_comparable=True, supermarkets=["jauserve"]
        )
        == []
    )
    assert (
        CategoryRepository(conn).list_with_offer_counts(
            only_comparable=True, min_supermarkets=3
        )
        == []
    )
    filtered = CategoryRepository(conn).list_with_offer_counts(
        only_comparable=True, supermarkets=["savegnago", "jauserve"]
    )
    assert [category.slug for category in filtered] == ["feijao"]


def test_get_product_returns_none_for_unknown_id(conn: sqlite3.Connection) -> None:
    """Return None instead of raising for a missing product."""
    assert ProductRepository(conn).get_product(999) is None


def test_list_product_comparisons_matches_ean_across_supermarkets(
    conn: sqlite3.Connection, supermarket_id: int, store_id: int
) -> None:
    """Group active offers by EAN, deduplicate multi-store offers, and compute savings."""
    jau_id = SupermarketRepository(conn).upsert(
        slug="jauserve",
        name="Jau Serve",
        website="https://www.jauserve.com.br",
        city="Sao Carlos",
    )
    StoreRepository(conn).upsert(
        supermarket_id=jau_id,
        region_key="13560-190",
        name="Jau Serve Centro",
        city="Sao Carlos",
    )
    StoreRepository(conn).upsert(
        supermarket_id=jau_id,
        region_key="13560-462",
        name="Jau Serve Av Sao Carlos",
        city="Sao Carlos",
    )

    products = ProductRepository(conn)
    # Matched product: Savegnago is cheaper and has brand metadata
    sav_mayo = products.upsert_offer(
        make_offer(
            name="Maionese Hellmanns Light 500g",
            external_id="sav-1",
            ean="7894000050720",
            brand="HELLMANNS",
            image_url="https://example.com/mayo.jpg",
            current_price=Decimal("10.90"),
            previous_price=Decimal("13.99"),
        )
    )
    # Jau Serve has two stores for the same product; cheapest (12.99) should win
    products.upsert_offer(
        make_offer(
            name="Maionese Light Hellmanns Pote 500g",
            external_id="jau-1",
            ean="7894000050720",
            brand=None,
            category_name="Promocoes e Ofertas",
            category_slug="promocoes-e-ofertas",
            current_price=Decimal("13.50"),
            previous_price=None,
            supermarket_slug="jauserve",
            store_region_key="13560-190",
        )
    )
    products.upsert_offer(
        make_offer(
            name="Maionese Light Hellmanns Pote 500g",
            external_id="jau-1",
            ean="7894000050720",
            brand=None,
            category_name="Promocoes e Ofertas",
            category_slug="promocoes-e-ofertas",
            current_price=Decimal("12.99"),
            previous_price=None,
            supermarket_slug="jauserve",
            store_region_key="13560-462",
        )
    )

    # Second matched product with larger absolute savings
    products.upsert_offer(
        make_offer(
            name="Cafe Pilao 500g",
            external_id="sav-2",
            ean="7896089011357",
            brand="PILAO",
            current_price=Decimal("19.90"),
            previous_price=None,
        )
    )
    products.upsert_offer(
        make_offer(
            name="Cafe Tradicional Pilao 500g",
            external_id="jau-2",
            ean="7896089011357",
            brand=None,
            current_price=Decimal("24.90"),
            previous_price=None,
            supermarket_slug="jauserve",
            store_region_key="13560-190",
        )
    )

    # Single-supermarket product (must be excluded when min_supermarkets=2)
    products.upsert_offer(
        make_offer(
            name="Biscoito Unico",
            external_id="sav-3",
            ean="7891000100103",
            current_price=Decimal("4.99"),
            previous_price=None,
        )
    )

    # Inactive offer in second supermarket (must not create a match)
    sav_inactive = products.upsert_offer(
        make_offer(
            name="Produto Inativo",
            external_id="sav-4",
            ean="7891000053508",
            current_price=Decimal("5.00"),
            previous_price=None,
        )
    )
    jau_inactive = products.upsert_offer(
        make_offer(
            name="Produto Inativo",
            external_id="jau-4",
            ean="7891000053508",
            brand=None,
            current_price=Decimal("7.00"),
            previous_price=None,
            supermarket_slug="jauserve",
            store_region_key="13560-190",
        )
    )
    conn.execute("UPDATE offers SET is_active = 0 WHERE id = ?", (jau_inactive.offer_id,))

    page = products.list_product_comparisons()
    assert page.total == 2
    # Cafe has ~20.08% savings vs Mayo ~16.09%
    assert [item.ean for item in page.items] == ["7896089011357", "7894000050720"]

    mayo = page.items[1]
    assert mayo.brand == "HELLMANNS"
    assert mayo.image_url == "https://example.com/mayo.jpg"
    assert mayo.supermarket_count == 2
    assert mayo.min_price == Decimal("10.90")
    assert mayo.max_price == Decimal("12.99")
    assert mayo.savings_amount == Decimal("2.09")
    assert mayo.savings_pct == Decimal("16.09")
    assert mayo.best_supermarket_slug == "savegnago"
    assert [o.supermarket_slug for o in mayo.offers] == ["savegnago", "jauserve"]
    assert [o.current_price for o in mayo.offers] == [Decimal("10.90"), Decimal("12.99")]

    # Search by term that only exists in one supermarket's name still returns both offers
    pote_page = products.list_product_comparisons(q="Pote")
    assert pote_page.total == 1
    assert pote_page.items[0].supermarket_count == 2

    # Search by brand that only exists in Savegnago still returns both offers
    brand_page = products.list_product_comparisons(q="HELLMANNS")
    assert brand_page.total == 1
    assert brand_page.items[0].supermarket_count == 2

    # Single-supermarket threshold includes exclusive items
    all_page = products.list_product_comparisons(min_supermarkets=1, sort="min_price_asc")
    assert all_page.total == 4
    assert all_page.items[0].ean == "7891000100103"

    # compare_product works for matched and unmatched products
    by_product = products.compare_product(sav_mayo.product_id)
    assert by_product is not None
    assert by_product.supermarket_count == 2
    assert by_product.min_price == Decimal("10.90")

    unmatched = products.compare_product(sav_inactive.product_id)
    assert unmatched is not None
    assert unmatched.supermarket_count == 1
    assert unmatched.savings_amount == Decimal("0.00")

    no_ean = products.upsert_offer(
        make_offer(
            name="Laranja Pera 1kg",
            external_id="sav-5",
            ean=None,
            current_price=Decimal("3.99"),
            previous_price=None,
        )
    )
    no_ean_comp = products.compare_product(no_ean.product_id)
    assert no_ean_comp is not None
    assert no_ean_comp.ean is None
    assert no_ean_comp.supermarket_count == 1
    assert no_ean_comp.best_supermarket_slug == "savegnago"

    assert products.compare_product(999999) is None


def test_campaign_isolation_expiration_and_offer_stores(
    conn: sqlite3.Connection, supermarket_id: int
) -> None:
    """Isolate deactivation by channel/campaign, expire old offers, and sync offer_stores."""
    stores = StoreRepository(conn)
    store_06 = stores.upsert(supermarket_id, "store-06", "Store 06", "Sao Carlos")
    store_07 = stores.upsert(supermarket_id, "store-07", "Store 07", "Sao Carlos")

    products = ProductRepository(conn)
    offers_repo = OfferRepository(conn)

    online_offer = make_offer(
        name="Arroz Tipo 1 5kg",
        external_id="arroz-1",
        current_price=Decimal("24.90"),
        previous_price=None,
        store_region_key=None,
    ).model_copy(update={"channel": "online", "campaign_key": None})

    flyer_a_offer = make_offer(
        name="Cafe Torrado 500g",
        external_id=None,
        current_price=Decimal("15.90"),
        previous_price=Decimal("18.90"),
        store_region_key=None,
    ).model_copy(
        update={
            "channel": "physical",
            "campaign_key": "weekend-flyer",
            "store_scope": "all",
            "club_price": Decimal("13.90"),
            "club_type": "js_card",
            "requires_membership": False,
            "limit_per_customer": "3 units per CPF",
        }
    )

    flyer_b_offer = make_offer(
        name="Picanha Bovina kg",
        external_id=None,
        current_price=Decimal("49.90"),
        previous_price=None,
        store_region_key=None,
        valid_until=datetime(2020, 1, 1, 0, 0, tzinfo=UTC),
    ).model_copy(
        update={
            "channel": "physical",
            "campaign_key": "protein-flyer",
            "store_scope": "specific",
        }
    )

    res_online = products.upsert_offer(
        online_offer, supermarket_id=supermarket_id, store_id=None, store_id_resolved=True
    )
    res_flyer_a = products.upsert_offer(
        flyer_a_offer,
        supermarket_id=supermarket_id,
        store_id=None,
        store_id_resolved=True,
        store_ids=[store_06, store_07],
    )
    res_flyer_b = products.upsert_offer(
        flyer_b_offer,
        supermarket_id=supermarket_id,
        store_id=None,
        store_id_resolved=True,
        store_ids=[store_06],
    )

    assert products.list_offer_store_ids(res_flyer_a.offer_id) == [store_06, store_07]
    assert products.list_offer_store_ids(res_flyer_b.offer_id) == [store_06]

    # Deactivating missing offers in weekend-flyer must not touch online or protein-flyer.
    deactivated = products.deactivate_missing_offers(
        supermarket_id,
        None,
        [],
        channel="physical",
        campaign_key="weekend-flyer",
    )
    assert deactivated == 1

    online_page = offers_repo.list_offers(channel="online", active=True)
    assert online_page.total == 1
    assert online_page.items[0].id == res_online.offer_id

    physical_page = offers_repo.list_offers(channel="physical", active=True)
    assert physical_page.total == 1
    assert physical_page.items[0].id == res_flyer_b.offer_id

    # Expired physical offers are deactivated without touching online offers.
    expired_count = products.deactivate_expired_offers(
        supermarket_id,
        channel="physical",
        now=datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
    )
    assert expired_count == 1
    assert offers_repo.list_offers(channel="physical", active=True).total == 0
    assert offers_repo.list_offers(channel="online", active=True).total == 1


def test_scrape_extraction_repository_cache_lookup(
    conn: sqlite3.Connection, supermarket_id: int
) -> None:
    """Persist band extractions and return the latest status per `(page, band)`."""
    runs = ScrapeRunRepository(conn)
    run1 = runs.start(supermarket_id)
    repo = ScrapeExtractionRepository(conn)

    repo.insert(
        RawExtraction(
            scrape_run_id=run1,
            supermarket_id=supermarket_id,
            channel="physical",
            campaign_key="weekend-flyer",
            extraction_type="flyer_pdf_band",
            source_url="https://example.com/flyer.pdf",
            file_path="data/flyers/jauserve/abc.pdf",
            file_size_bytes=1024,
            page_number=1,
            band_index=0,
            payload_sha256="sha-1",
            model_name="gemini-2.5-flash",
            prompt_version="v1",
            parser_version="v1",
            status="success",
            raw_payload='{"items": []}',
        )
    )
    repo.insert(
        RawExtraction(
            scrape_run_id=run1,
            supermarket_id=supermarket_id,
            channel="physical",
            campaign_key="weekend-flyer",
            extraction_type="flyer_pdf_band",
            source_url="https://example.com/flyer.pdf",
            file_path="data/flyers/jauserve/abc.pdf",
            file_size_bytes=1024,
            page_number=1,
            band_index=1,
            payload_sha256="sha-1",
            model_name="gemini-2.5-flash",
            prompt_version="v1",
            parser_version="v1",
            status="failed",
            error="timeout",
            raw_payload="{}",
        )
    )

    run2 = runs.start(supermarket_id)
    repo.insert(
        RawExtraction(
            scrape_run_id=run2,
            supermarket_id=supermarket_id,
            channel="physical",
            campaign_key="weekend-flyer",
            extraction_type="flyer_pdf_band",
            source_url="https://example.com/flyer.pdf",
            file_path="data/flyers/jauserve/abc.pdf",
            file_size_bytes=1024,
            page_number=1,
            band_index=1,
            payload_sha256="sha-1",
            model_name="gemini-2.5-flash",
            prompt_version="v1",
            parser_version="v1",
            status="success",
            raw_payload='{"items": [{"name": "Rice"}]}',
        )
    )

    latest = repo.get_latest_by_band(
        supermarket_id=supermarket_id,
        extraction_type="flyer_pdf_band",
        payload_sha256="sha-1",
        model_name="gemini-2.5-flash",
        prompt_version="v1",
        parser_version="v1",
    )
    assert set(latest.keys()) == {(1, 0), (1, 1)}
    assert latest[(1, 0)].status == "success"
    assert latest[(1, 1)].status == "success"
    assert len(repo.list_by_run(run1)) == 2
    assert len(repo.list_by_run(run2)) == 1
