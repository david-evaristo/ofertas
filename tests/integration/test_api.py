"""Integration tests for the read-only REST API."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.config import get_settings
from app.domain.schemas import OfferIn
from app.persistence.database import get_connection
from app.persistence.repositories import (
    ProductRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.normalizer import make_content_hash, make_dedup_key
from app.processing.prices import calculate_discount_pct

REGION_KEY = "13563-150"
SOURCE_URL = "https://www.savegnago.com.br/promocoes"
VALID_UNTIL = datetime(2027, 12, 11, 16, 46, 43, tzinfo=UTC)


def build_offer(
    *,
    name: str,
    external_id: str,
    brand: str | None,
    category_name: str,
    category_slug: str,
    current_price: str,
    previous_price: str | None,
    ean: str | None = None,
    supermarket_slug: str = "savegnago",
    store_region_key: str = REGION_KEY,
) -> OfferIn:
    """Build a normalized offer for API tests."""
    current = Decimal(current_price)
    previous = None if previous_price is None else Decimal(previous_price)
    tags = ["Ofertas da Semana"]
    return OfferIn(
        supermarket_slug=supermarket_slug,
        store_region_key=store_region_key,
        external_id=external_id,
        sku_id=f"sku-{external_id}",
        ean=ean,
        name=name,
        brand=brand,
        unit="un",
        category_name=category_name,
        category_slug=category_slug,
        dedup_key=make_dedup_key(name, brand, "un"),
        current_price=current,
        previous_price=previous,
        discount_pct=calculate_discount_pct(current, previous),
        valid_until=VALID_UNTIL,
        campaign_tags=tags,
        source_url=SOURCE_URL,
        content_hash=make_content_hash(current, previous, None, VALID_UNTIL, tags),
    )


def seed_catalog(db_path: Path) -> None:
    """Seed one supermarket, one store, and two active offers."""
    with get_connection(db_path) as conn:
        supermarket_id = SupermarketRepository(conn).upsert(
            slug="savegnago",
            name="Savegnago",
            website="https://www.savegnago.com.br",
            city="Sao Carlos",
        )
        StoreRepository(conn).upsert(
            supermarket_id=supermarket_id,
            region_key=REGION_KEY,
            name="Savegnago Sao Carlos",
            city="Sao Carlos",
        )
        products = ProductRepository(conn)
        products.upsert_offer(
            build_offer(
                name="Feijao carioca 1kg",
                external_id="100",
                brand="Broto Legal",
                category_name="Feijao",
                category_slug="feijao",
                current_price="8.79",
                previous_price="9.49",
            )
        )
        products.upsert_offer(
            build_offer(
                name="Arroz branco 5kg",
                external_id="200",
                brand="Camil",
                category_name="Mercearia",
                category_slug="mercearia",
                current_price="24.90",
                previous_price=None,
            )
        )


def test_health_reports_database_connectivity(client: TestClient) -> None:
    """Health check succeeds against an initialized database."""
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_list_supermarkets_and_stores(client: TestClient, db_path: Path) -> None:
    """Expose supermarkets and their monitored stores."""
    seed_catalog(db_path)

    supermarkets = client.get("/supermarkets")
    assert supermarkets.status_code == 200
    payload = supermarkets.json()
    assert payload["total"] == 1
    assert payload["items"][0]["slug"] == "savegnago"

    stores = client.get("/supermarkets/savegnago/stores")
    assert stores.status_code == 200
    store_payload = stores.json()
    assert store_payload["total"] == 1
    assert store_payload["items"][0]["region_key"] == REGION_KEY

    missing = client.get("/supermarkets/unknown/stores")
    assert missing.status_code == 404


def test_list_categories_with_offer_counts(client: TestClient, db_path: Path) -> None:
    """Return categories ordered by name with active offer counts."""
    seed_catalog(db_path)

    response = client.get("/categories")

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 2
    counts = {item["slug"]: item["offer_count"] for item in payload["items"]}
    assert counts == {"feijao": 1, "mercearia": 1}


def test_list_products_with_filters_and_pagination(
    client: TestClient, db_path: Path
) -> None:
    """Filter products by text, category, price, and discount."""
    seed_catalog(db_path)

    all_products = client.get("/products")
    assert all_products.status_code == 200
    assert all_products.json()["total"] == 2

    by_name = client.get("/products", params={"q": "feijao"}).json()
    assert by_name["total"] == 1
    assert by_name["items"][0]["name"] == "Feijao carioca 1kg"

    by_category = client.get("/products", params={"category": "mercearia"}).json()
    assert by_category["total"] == 1
    assert by_category["items"][0]["brand"] == "Camil"

    by_price = client.get(
        "/products", params={"min_price": "20", "max_price": "30"}
    ).json()
    assert by_price["total"] == 1

    discounted = client.get("/products", params={"only_discounted": "true"}).json()
    assert discounted["total"] == 1
    assert discounted["items"][0]["active_offer"]["discount_pct"] is not None

    page = client.get("/products", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 2
    assert page["limit"] == 1
    assert page["offset"] == 1
    assert len(page["items"]) == 1


def test_product_detail_includes_price_history(
    client: TestClient, db_path: Path
) -> None:
    """Return product details, active offer, and price history."""
    seed_catalog(db_path)
    product_id = client.get("/products", params={"q": "feijao"}).json()["items"][0]["id"]

    response = client.get(f"/products/{product_id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["active_offer"] is not None
    assert len(payload["price_history"]) == 1
    assert Decimal(str(payload["price_history"][0]["current_price"])) == Decimal("8.79")

    assert client.get("/products/9999").status_code == 404


def test_list_offers_sorting_and_active_filter(
    client: TestClient, db_path: Path
) -> None:
    """Sort offers by discount or price and filter by active state."""
    seed_catalog(db_path)

    active = client.get("/offers").json()
    assert active["total"] == 2
    assert active["items"][0]["product_name"] == "Feijao carioca 1kg"

    by_price = client.get("/offers", params={"sort": "price_asc"}).json()
    prices = [Decimal(str(item["current_price"])) for item in by_price["items"]]
    assert prices == sorted(prices)

    by_category = client.get("/offers", params={"category": "feijao"}).json()
    assert by_category["total"] == 1

    unknown_sort = client.get("/offers", params={"sort": "unknown"})
    assert unknown_sort.status_code == 422


def test_offer_price_change_deactivates_previous_offer(
    client: TestClient, db_path: Path
) -> None:
    """Expose historical offers after a product price changes."""
    seed_catalog(db_path)
    product = client.get("/products", params={"q": "feijao"}).json()["items"][0]

    with get_connection(db_path) as conn:
        ProductRepository(conn).upsert_offer(
            build_offer(
                name="Feijao carioca 1kg",
                external_id="100",
                brand="Broto Legal",
                category_name="Feijao",
                category_slug="feijao",
                current_price="7.99",
                previous_price="8.79",
            )
        )

    active = client.get("/offers").json()
    assert active["total"] == 2

    inactive = client.get("/offers", params={"active": "false"}).json()
    assert inactive["total"] == 1
    assert Decimal(str(inactive["items"][0]["current_price"])) == Decimal("8.79")

    history = client.get(f"/products/{product['id']}").json()["price_history"]
    assert len(history) == 2


def test_cors_allows_configured_frontend_origin(client: TestClient) -> None:
    """Return CORS headers for configured frontend origins on GET requests."""
    origin = "http://localhost:5173"
    response = client.get("/health", headers={"Origin": origin})

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == origin

    disallowed = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert disallowed.status_code == 200
    assert disallowed.headers.get("access-control-allow-origin") is None


def test_compare_products_endpoints(client: TestClient, db_path: Path) -> None:
    """Compare EAN-matched products across supermarkets via list and detail routes."""
    seed_catalog(db_path)
    with get_connection(db_path) as conn:
        jau_id = SupermarketRepository(conn).upsert(
            slug="jauserve",
            name="Jau Serve",
            website="https://www.jauserve.com.br",
            city="Sao Carlos",
        )
        StoreRepository(conn).upsert(
            supermarket_id=jau_id,
            region_key="13560-190",
            name="Jau Serve Sao Carlos",
            city="Sao Carlos",
        )
        products = ProductRepository(conn)
        sav_mayo = products.upsert_offer(
            build_offer(
                name="Maionese Hellmanns Light 500g",
                external_id="300",
                ean="7894000050720",
                brand="HELLMANNS",
                category_name="Mercearia",
                category_slug="mercearia",
                current_price="10.90",
                previous_price="13.99",
            )
        )
        products.upsert_offer(
            build_offer(
                name="Maionese Light Hellmanns Pote 500g",
                external_id="400",
                ean="7894000050720",
                brand=None,
                category_name="Promocoes",
                category_slug="promocoes",
                current_price="12.99",
                previous_price=None,
                supermarket_slug="jauserve",
                store_region_key="13560-190",
            )
        )

    response = client.get("/products/compare")
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1
    item = payload["items"][0]
    assert item["ean"] == "7894000050720"
    assert item["supermarket_count"] == 2
    assert item["best_supermarket_slug"] == "savegnago"
    assert Decimal(str(item["savings_amount"])) == Decimal("2.09")
    assert Decimal(str(item["savings_pct"])) == Decimal("16.09")

    detail = client.get(f"/products/{sav_mayo.product_id}/compare")
    assert detail.status_code == 200
    assert detail.json()["ean"] == "7894000050720"
    assert len(detail.json()["offers"]) == 2

    comparable_categories = client.get(
        "/categories", params={"only_comparable": "true"}
    )
    assert comparable_categories.status_code == 200
    assert comparable_categories.json()["total"] == 2
    assert [item["slug"] for item in comparable_categories.json()["items"]] == [
        "mercearia",
        "promocoes",
    ]

    single_chain = client.get(
        "/categories",
        params={"only_comparable": "true", "supermarket": "savegnago"},
    )
    assert single_chain.status_code == 200
    assert single_chain.json()["total"] == 0

    three_chains = client.get(
        "/categories",
        params={"only_comparable": "true", "min_supermarkets": 3},
    )
    assert three_chains.status_code == 200
    assert three_chains.json()["total"] == 0

    invalid = client.get("/products/compare", params={"min_supermarkets": 0})
    assert invalid.status_code == 422

    missing = client.get("/products/999999/compare")
    assert missing.status_code == 404


def test_filter_offers_and_products_by_channel_and_expose_club_fields(
    client: TestClient, db_path: Path
) -> None:
    """Filter `/offers` and `/products` by `channel` and return club/store_scope fields."""
    seed_catalog(db_path)

    with get_connection(db_path) as conn:
        jau_id = SupermarketRepository(conn).upsert(
            slug="jauserve",
            name="Jau Serve",
            website="https://jauservesupermercados.com.br",
            city="Sao Carlos",
        )
        products = ProductRepository(conn)
        physical_offer = build_offer(
            name="Cafe Jau Physical 500g",
            external_id="jau-phys-1",
            brand="Igor",
            category_name="Mercearia",
            category_slug="mercearia",
            current_price="15.90",
            previous_price="17.90",
            supermarket_slug="jauserve",
            store_region_key=REGION_KEY,
        ).model_copy(
            update={
                "store_region_key": None,
                "channel": "physical",
                "campaign_key": "weekend-flyer",
                "store_scope": "all",
                "club_price": Decimal("13.90"),
                "club_type": "jauserve_plus",
                "requires_membership": False,
                "limit_per_customer": "3 units",
            }
        )
        products.upsert_offer(
            physical_offer,
            supermarket_id=jau_id,
            store_id=None,
            store_id_resolved=True,
        )

    phys_offers = client.get("/offers", params={"channel": "physical"})
    assert phys_offers.status_code == 200
    assert phys_offers.json()["total"] == 1
    item = phys_offers.json()["items"][0]
    assert item["channel"] == "physical"
    assert item["campaign_key"] == "weekend-flyer"
    assert item["store_scope"] == "all"
    assert Decimal(str(item["club_price"])) == Decimal("13.90")
    assert item["club_type"] == "jauserve_plus"
    assert item["limit_per_customer"] == "3 units"

    online_offers = client.get("/offers", params={"channel": "online"})
    assert online_offers.status_code == 200
    assert online_offers.json()["total"] == 2

    phys_products = client.get("/products", params={"channel": "physical"})
    assert phys_products.status_code == 200
    assert phys_products.json()["total"] == 1
    assert phys_products.json()["items"][0]["active_offer"]["channel"] == "physical"


def test_compare_products_supports_match_levels_price_mode_and_unit_price(
    client: TestClient, db_path: Path
) -> None:
    """Compare standardized products dynamically with unit_price, price_mode, and levels."""
    from app.config import Settings
    from app.services.standardization import standardize_active_products

    with get_connection(db_path) as conn:
        sav_id = SupermarketRepository(conn).upsert(
            slug="savegnago",
            name="Savegnago",
            website="https://www.savegnago.com.br",
            city="Sao Carlos",
        )
        tonin_id = SupermarketRepository(conn).upsert(
            slug="supertonin",
            name="Super Tonin",
            website="https://www.supertonin.com.br",
            city="Sao Carlos",
        )
        products = ProductRepository(conn)
        products.upsert_offer(
            build_offer(
                name="Lava Roupas em Po Omo 720g",
                external_id="sav-omo",
                brand="Omo",
                category_name="Limpeza",
                category_slug="limpeza",
                current_price="16.99",
                previous_price=None,
                supermarket_slug="savegnago",
                store_region_key="store-1",
            ).model_copy(
                update={
                    "unit": "720g",
                    "store_region_key": None,
                    "channel": "physical",
                    "club_price": Decimal("13.99"),
                    "club_type": "save_ganhe",
                }
            ),
            supermarket_id=sav_id,
            store_id=None,
            store_id_resolved=True,
        )
        products.upsert_offer(
            build_offer(
                name="Lava Roupas em Po Omo Caixa 1,4 kg",
                external_id="tonin-omo",
                brand="Omo",
                category_name="Limpeza",
                category_slug="limpeza",
                current_price="18.99",
                previous_price=None,
                supermarket_slug="supertonin",
                store_region_key="store-1",
            ).model_copy(
                update={
                    "unit": "1,4kg",
                    "store_region_key": None,
                    "channel": "physical",
                    "club_type": "meu_tonin",
                    "requires_membership": True,
                }
            ),
            supermarket_id=tonin_id,
            store_id=None,
            store_id_resolved=True,
        )
        standardize_active_products(
            conn,
            Settings(_env_file=None, database_path=db_path, matching_min_confidence=0.60),  # type: ignore[call-arg]
            use_llm=False,
        )

    # Best mode includes requires_membership=True and club_price, comparing by R$/kg
    best_resp = client.get(
        "/products/compare",
        params={"match_level": "same_brand", "price_mode": "best", "channel": "physical"},
    )
    assert best_resp.status_code == 200
    body = best_resp.json()
    assert body["total"] == 1
    group = body["items"][0]
    assert group["match_level"] == "same_brand"
    assert group["comparison_unit"] == "kg"
    assert group["best_supermarket_slug"] == "supertonin"
    assert Decimal(str(group["min_price"])) == Decimal("13.56")
    assert Decimal(str(group["max_price"])) == Decimal("19.43")
    assert group["offers"][0]["price_is_club"] is True
    assert Decimal(str(group["offers"][1]["effective_price"])) == Decimal("13.99")

    # Regular mode excludes requires_membership=True, leaving < 2 supermarkets
    regular_resp = client.get(
        "/products/compare",
        params={"match_level": "same_brand", "price_mode": "regular"},
    )
    assert regular_resp.status_code == 200
    assert regular_resp.json()["total"] == 0


def test_media_static_files_serves_extracted_png(
    db_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /media/<slug>/<file>.png should serve extracted flyer PNGs."""
    media_dir = tmp_path / "media"
    target = media_dir / "savegnago" / "sample.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    monkeypatch.setenv("FLYER_MEDIA_DIR", str(media_dir))
    get_settings.cache_clear()
    try:
        app = create_app(db_path)
        with TestClient(app) as local_client:
            resp = local_client.get("/media/savegnago/sample.png")
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("image/png")
            assert resp.content.startswith(b"\x89PNG")
    finally:
        get_settings.cache_clear()
