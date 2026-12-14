"""Unit tests for deterministic online-catalog EAN and image enrichment."""

import sqlite3
from collections.abc import Iterator
from decimal import Decimal

import pytest

from app.domain.schemas import RawOffer
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    ScrapeRunRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.catalog_enrichment import (
    CatalogMetadata,
    build_catalog_index,
    enrich_missing_eans_in_db,
    enrich_offers_from_online_catalog,
    extract_brand_tokens,
    is_ean_expected,
    is_multi_variant_offer,
    load_online_catalog_metadata,
    resolve_catalog_match,
)
from app.processing.normalizer import make_dedup_key
from app.services.ingestion import ingest_raw_offers


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


def _offer(
    name: str,
    *,
    brand: str | None = None,
    unit: str | None = "un",
    ean: str | None = None,
    image_url: str | None = None,
) -> RawOffer:
    """Build a minimal physical `RawOffer` for enrichment tests."""
    return RawOffer(
        supermarket_slug="supertonin",
        channel="physical",
        name=name,
        brand=brand,
        unit=unit,
        ean=ean,
        image_url=image_url,
        raw_current_price="9.99",
        source_url="https://www.luiztonin.com.br/flyer.pdf",
    )


def test_enrich_matches_exact_dedup_key_and_unambiguous_measure_tokens() -> None:
    """Enrich EAN and image_url on exact dedup_key or unique token+measure match."""
    catalog = [
        CatalogMetadata(
            name="White Rice Type 1 5kg",
            brand="Brand A",
            dedup_key=make_dedup_key("White Rice Type 1 5kg", "Brand A", "5kg"),
            ean="7891111111111",
            image_url="https://img.example.com/rice.jpg",
        ),
        CatalogMetadata(
            name="Beer Heineken Can 473ml",
            brand=None,
            dedup_key=make_dedup_key("Beer Heineken Can 473ml", None, "un"),
            ean="7892222222222",
            image_url="https://img.example.com/heineken.jpg",
        ),
    ]

    offers = [
        _offer("White Rice Type 1 5kg", brand="Brand A", unit="5kg"),
        _offer("Heineken 473ml", brand="Heineken", unit="473ml"),
    ]
    enriched = enrich_offers_from_online_catalog(offers, catalog)

    assert enriched[0].ean == "7891111111111"
    assert enriched[0].image_url == "https://img.example.com/rice.jpg"
    assert enriched[1].ean == "7892222222222"
    assert enriched[1].image_url == "https://img.example.com/heineken.jpg"


def test_enrich_rejects_ambiguous_and_mismatched_measure_candidates() -> None:
    """Refuse ambiguous matches or different package sizes to avoid false positives."""
    catalog = [
        CatalogMetadata(
            name="Yogurt Brand X Strawberry 170g",
            brand=None,
            dedup_key=make_dedup_key("Yogurt Brand X Strawberry 170g", None, "un"),
            ean="7893333333333",
            image_url="https://img.example.com/yogurt-straw.jpg",
        ),
        CatalogMetadata(
            name="Yogurt Brand X Honey 170g",
            brand=None,
            dedup_key=make_dedup_key("Yogurt Brand X Honey 170g", None, "un"),
            ean="7894444444444",
            image_url="https://img.example.com/yogurt-honey.jpg",
        ),
        CatalogMetadata(
            name="Olive Oil Gallo 500ml",
            brand=None,
            dedup_key=make_dedup_key("Olive Oil Gallo 500ml", None, "un"),
            ean="7895555555555",
            image_url="https://img.example.com/oil-500.jpg",
        ),
    ]

    offers = [
        # Ambiguous: matches both Strawberry and Honey 170g
        _offer("Yogurt Brand X 170g", unit="170g"),
        # Different measure: 250ml vs 500ml
        _offer("Olive Oil Gallo 250ml", unit="250ml"),
    ]
    enriched = enrich_offers_from_online_catalog(offers, catalog)

    assert enriched[0].ean is None
    assert enriched[0].image_url is None
    assert enriched[1].ean is None
    assert enriched[1].image_url is None


def test_load_online_catalog_metadata_filters_to_online_channel(conn: sqlite3.Connection) -> None:
    """Load only products with active or historical `online` channel offers."""
    sm_id = SupermarketRepository(conn).upsert(
        "supertonin",
        "Super Tonin",
        "https://www.supertonin.com.br",
        "Sao Carlos",
    )
    store_id = StoreRepository(conn).upsert(sm_id, "cd-8", "Super Tonin Sao Carlos", "Sao Carlos")
    run_id = ScrapeRunRepository(conn).start(sm_id, store_id)
    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="supertonin",
                store_region_key="cd-8",
                channel="online",
                external_id="on-1",
                ean="7890000000001",
                image_url="https://img.example.com/on1.jpg",
                name="Online Milk 1L",
                unit="1L",
                raw_current_price="5.49",
                source_url="https://www.supertonin.com.br/p/1",
            ),
            RawOffer(
                supermarket_slug="supertonin",
                store_region_keys=[],
                channel="physical",
                ean="7890000000002",
                name="Physical Only Bread",
                unit="un",
                raw_current_price="8.99",
                source_url="https://www.luiztonin.com.br/flyer.pdf",
            ),
        ],
        supermarket_slug="supertonin",
        store_region_key="cd-8",
        supermarket_id=sm_id,
        store_id=store_id,
        run_id=run_id,
        default_channel="online",
    )
    conn.commit()

    catalog = load_online_catalog_metadata(conn, sm_id)
    assert [entry.name for entry in catalog] == ["Online Milk 1L"]


def test_load_online_catalog_metadata_across_all_supermarkets_and_backfill(
    conn: sqlite3.Connection,
) -> None:
    """Share known EANs across supermarkets when cross-supermarket backfill runs."""
    sm_a = SupermarketRepository(conn).upsert(
        "savegnago", "Savegnago", "https://www.savegnago.com.br", "Sao Carlos"
    )
    sm_b = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "Sao Carlos"
    )
    store_a = StoreRepository(conn).upsert(sm_a, "13563-150", "Savegnago SC", "Sao Carlos")
    store_b = StoreRepository(conn).upsert(sm_b, "13560-190", "Jau Serve SC", "Sao Carlos")
    run_a = ScrapeRunRepository(conn).start(sm_a, store_a)
    run_b = ScrapeRunRepository(conn).start(sm_b, store_b)

    ingest_raw_offers(
        conn,
        [
            RawOffer(
                supermarket_slug="savegnago",
                store_region_key="13563-150",
                channel="online",
                external_id="sg-1",
                ean="7891000100103",
                name="Nescau Achocolatado 900g",
                brand="Nescau",
                unit="900g",
                raw_current_price="24.90",
                source_url="https://www.savegnago.com.br/p/1",
            )
        ],
        supermarket_slug="savegnago",
        store_region_key="13563-150",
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
                store_region_key="13560-190",
                channel="physical",
                name="Achocolatado Nescau 900g",
                brand="Nescau",
                unit="900g",
                raw_current_price="23.99",
                source_url="https://www.jauserve.com.br/flyer.pdf",
            )
        ],
        supermarket_slug="jauserve",
        store_region_key="13560-190",
        supermarket_id=sm_b,
        store_id=store_b,
        run_id=run_b,
        default_channel="physical",
    )
    conn.commit()

    all_catalog = load_online_catalog_metadata(conn, sm_b, include_all_supermarkets=True)
    assert len(all_catalog) == 1
    assert all_catalog[0].ean == "7891000100103"

    updated = enrich_missing_eans_in_db(conn)
    assert updated == 1
    row = conn.execute(
        "SELECT ean FROM products WHERE supermarket_id = ?",
        (sm_b,),
    ).fetchone()
    assert row["ean"] == "7891000100103"


def test_is_multi_variant_offer_detects_alternatives_without_c_slash_false_positives() -> None:
    """Detect multi-SKU offers across name, unit, and brand while allowing `c/6` packs."""
    assert is_multi_variant_offer("Panettone Casa Suica frutas ou gotas de chocolate") is True
    assert is_multi_variant_offer("Linguica suina Seara", unit="500g ou 600g") is True
    assert is_multi_variant_offer("Bitter", brand="Campari/Aperol") is True
    assert is_multi_variant_offer("Cerveja", unit="748ml/750ml") is True
    assert is_multi_variant_offer("Iogurte Grego Vigor sabores 90g") is True
    assert is_multi_variant_offer("Absorvente Sym Suave c/8 Unidades", unit="c/8") is False
    assert is_multi_variant_offer("Arroz Branco Tipo 1 5kg", unit="5kg", brand="Camil") is False


def test_catalog_enrichment_blocks_multi_variant_ean_and_variant_mismatches() -> None:
    """Reject multi-variant EANs, refil/aparelho, aerosol/locao, and cm mismatches."""
    catalog = [
        CatalogMetadata(
            name="Panetone Gotas de Chocolate 400g Casa Suica",
            brand="Casa Suica",
            dedup_key=make_dedup_key("Panetone Casa Suica frutas ou gotas", "Casa Suica", "400g"),
            ean="7896000111111",
            image_url="https://img.example.com/panetone.jpg",
        ),
        CatalogMetadata(
            name="Repelente Eletrico Liquido SBP 45 Noites Aparelho + Refil",
            brand="SBP",
            dedup_key=make_dedup_key(
                "Repelente Eletrico Liquido SBP 45 Noites Aparelho + Refil",
                "SBP",
                "un",
            ),
            ean="7896000222222",
            image_url="https://img.example.com/sbp.jpg",
        ),
        CatalogMetadata(
            name="Repelente Family Care Locao 200ml",
            brand="Repelex",
            dedup_key=make_dedup_key("Repelente Family Care Locao 200ml", "Repelex", "200ml"),
            ean="7896000333333",
            image_url="https://img.example.com/repelex.jpg",
        ),
        CatalogMetadata(
            name="Frigideira Aluminio Tramontina Antiaderente Loreto 24cm Verm",
            brand="Tramontina",
            dedup_key=make_dedup_key("Frigideira Tramontina Loreto 24cm", "Tramontina", "un"),
            ean="7896000444444",
            image_url="https://img.example.com/loreto24.jpg",
        ),
        CatalogMetadata(
            name="Panetone Chocolate Savegnago 400g",
            brand="Savegnago",
            dedup_key=make_dedup_key("Panetone Chocolate Savegnago 400g", "Savegnago", "400g"),
            ean="7896000555555",
            image_url="https://img.example.com/sav-panetone.jpg",
        ),
    ]
    index = build_catalog_index(catalog)

    # Multi-variant blocked even when dedup_key matches Layer 1A
    multi_res = resolve_catalog_match(
        name="Panettone Casa Suica frutas ou gotas",
        brand="Casa Suica",
        unit="400g",
        index=index,
        allow_representative_image=False,
    )
    assert multi_res is None

    # Refil vs Aparelho blocked
    assert (
        resolve_catalog_match(
            name="Inseticida eletrico SBP 45 noites refil",
            brand="SBP",
            unit="un",
            index=index,
        )
        is None
    )

    # Aerosol vs Locao blocked
    assert (
        resolve_catalog_match(
            name="Repelente aerosol Repelex 200ml",
            brand="Repelex",
            unit="200ml",
            index=index,
        )
        is None
    )

    # 28cm vs 24cm blocked
    assert (
        resolve_catalog_match(
            name="Frigideira Tramontina Loreto 28cm",
            brand="Tramontina",
            unit="un",
            index=index,
        )
        is None
    )

    # Private-label Savegnago preserved + panettone->panetone canonicalization
    own_brand = resolve_catalog_match(
        name="Panettone Savegnago Chocolate 400g",
        brand="Savegnago",
        unit="400g",
        supermarket_slug="savegnago",
        index=index,
    )
    assert own_brand is not None
    assert own_brand.ean == "7896000555555"

    # Mixed brand drops store token only when another brand is present
    assert extract_brand_tokens("Poli Savegnago", supermarket_slug="savegnago") == {"poli"}
    assert extract_brand_tokens("Savegnago", supermarket_slug="savegnago") == {"savegnago"}


def test_is_ean_expected_distinguishes_branded_kg_from_unbranded_bulk() -> None:
    """Keep branded kg items eligible while excluding unbranded bulk and multi-variant."""
    assert is_ean_expected("Peru temperado Seara", brand="Seara", unit="kg") is True
    assert is_ean_expected("Contra file bovino", brand=None, unit="kg") is False
    assert is_ean_expected("Mussarela fatiada", brand=None, unit="100g") is False
    assert (
        is_ean_expected("Banana nanica", brand=None, unit="un", category_name="Hortifruti")
        is False
    )
    assert is_ean_expected("Panettone frutas ou gotas", brand="Casa Suica", unit="400g") is False


def test_recover_brand_from_known_brands_rules() -> None:
    """Recover brands only on unique whole-word matches and prefer longest match."""
    from app.processing.catalog_enrichment import (
        recover_brand_from_known_brands,
        recover_missing_brands,
    )

    known = ["Vigor", "Max", "Max Titanium", "Danone", "3 Coracoes", "Nutrata"]

    assert recover_brand_from_known_brands("Iogurte Grego Vigor 90g", known) == "Vigor"
    assert (
        recover_brand_from_known_brands("Cafe Tradicional 3 Coracoes 500g", known)
        == "3 Coracoes"
    )
    # Whole-word check: "Max" must not match inside "Maximo".
    assert recover_brand_from_known_brands("Desinfetante Maximo 2L", known) is None
    # Longest match preferred over subsumed prefix.
    assert recover_brand_from_known_brands("Creatina Max Titanium 300g", known) == "Max Titanium"
    # Ambiguous when two independent brands match.
    assert recover_brand_from_known_brands("Iogurte Vigor ou Danone 170g", known) is None

    offers = [
        RawOffer(
            supermarket_slug="jauserve",
            channel="physical",
            name="Barra Proteica Nutrata 70g",
            brand=None,
            unit="un",
            raw_current_price=Decimal("7.99"),
            source_url="https://example.com/flyer.pdf",
        ),
        RawOffer(
            supermarket_slug="jauserve",
            channel="physical",
            name="Iogurte Grego Vigor 90g",
            brand="ExistingBrand",
            unit="un",
            raw_current_price=Decimal("2.99"),
            source_url="https://example.com/flyer.pdf",
        ),
    ]
    updated, count = recover_missing_brands(offers, known)
    assert count == 1
    assert updated[0].brand == "Nutrata"
    assert updated[1].brand == "ExistingBrand"


def test_equivalent_guard_tokens_zero_alcool_vs_zero() -> None:
    """Canonicalize `{zero, alcool}` to `{zero}` without merging distinct claims."""
    index = build_catalog_index(
        [
            CatalogMetadata(
                name="Cerveja Imperio Ultra Zero Lata 269ml",
                brand="Imperio",
                dedup_key="cerveja-imperio-ultra-zero-269ml",
                ean="7898738661227",
                image_url="https://cdn.example.com/imperio-zero.jpg",
                supermarket_id=1,
                supermarket_slug="jauserve",
            ),
            CatalogMetadata(
                name="Refrigerante Guarana Antarctica Sem Acucar Lata 350ml",
                brand="Antarctica",
                dedup_key="guarana-sem-acucar-350ml",
                ean="7891991010856",
                image_url="https://cdn.example.com/guarana-sem-acucar.jpg",
                supermarket_id=1,
                supermarket_slug="jauserve",
            ),
            CatalogMetadata(
                name="Margarina Qualy Cremosa Com Sal Pote 500g",
                brand="Qualy",
                dedup_key="margarina-qualy-com-sal-500g",
                ean="7891515435110",
                image_url="https://cdn.example.com/qualy-com-sal.jpg",
                supermarket_id=1,
                supermarket_slug="jauserve",
            ),
            CatalogMetadata(
                name="Margarina Qualy Cremosa Sem Sal Pote 500g",
                brand="Qualy",
                dedup_key="margarina-qualy-sem-sal-500g",
                ean="7891515435127",
                image_url="https://cdn.example.com/qualy-sem-sal.jpg",
                supermarket_id=1,
                supermarket_slug="jauserve",
            ),
        ]
    )

    beer = resolve_catalog_match(
        name="Cerveja Imperio Ultra Zero Alcool Lata 269ml",
        brand="Imperio",
        unit="un",
        supermarket_slug="jauserve",
        index=index,
    )
    assert beer is not None
    assert beer.ean == "7898738661227"

    # Keep "sem acucar" and "zero" separate.
    soda = resolve_catalog_match(
        name="Refrigerante Guarana Antarctica Zero Lata 350ml",
        brand="Antarctica",
        unit="un",
        supermarket_slug="jauserve",
        index=index,
    )
    assert soda is None

    # Keep "sem sal" and "com sal" ambiguous when flyer omits salt variant.
    butter = resolve_catalog_match(
        name="Margarina Qualy Cremosa Pote 500g",
        brand="Qualy",
        unit="un",
        supermarket_slug="jauserve",
        index=index,
    )
    assert butter is None
