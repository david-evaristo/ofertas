"""Read-only per-supermarket summaries for the terminal interface."""

import sqlite3
from dataclasses import dataclass

from app.collectors.registry import registered_slugs
from app.persistence.repositories import ScrapeRunRecord
from app.processing.catalog_enrichment import is_ean_expected
from app.services.catalog_stats import catalog_counts


@dataclass(frozen=True)
class SupermarketOverview:
    """Catalog totals and the latest scrape run for one supermarket scope."""

    slug: str | None
    name: str
    stores: int
    categories: int
    products: int
    active_offers: int
    last_run: ScrapeRunRecord | None
    active_products: int = 0
    active_ean_eligible: int = 0
    active_with_ean: int = 0
    active_with_image: int = 0
    active_with_brand: int = 0
    image_source_online: int = 0
    image_source_crop: int = 0
    active_standardized: int = 0
    catalog_reference_count: int = 0


def _display_name(slug: str) -> str:
    """Build a human-readable supermarket name from its slug."""
    if slug.endswith("-physical"):
        return f"{_display_name(slug.removesuffix('-physical'))} (Physical)"
    mapped = {"jauserve": "Jau Serve", "supertonin": "Super Tonin"}.get(slug)
    if mapped is not None:
        return mapped
    return slug.replace("-", " ").replace("_", " ").title()


def _run_from_row(row: sqlite3.Row) -> ScrapeRunRecord:
    """Convert a joined scrape run row into a `ScrapeRunRecord`."""
    return ScrapeRunRecord(
        id=row["id"],
        supermarket_slug=row["supermarket_slug"],
        store_id=row["store_id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        status=row["status"],
        items_found=row["items_found"],
        items_new=row["items_new"],
        items_updated=row["items_updated"],
        error=row["error"],
    )


def _latest_run(conn: sqlite3.Connection, supermarket_id: int) -> ScrapeRunRecord | None:
    """Return the most recent scrape run for a supermarket, if any."""
    row = conn.execute(
        """
        SELECT
            r.id,
            s.slug AS supermarket_slug,
            r.store_id,
            r.started_at,
            r.finished_at,
            r.status,
            r.items_found,
            r.items_new,
            r.items_updated,
            r.error
        FROM scrape_runs r
        JOIN supermarkets s ON s.id = r.supermarket_id
        WHERE r.supermarket_id = ?
        ORDER BY r.started_at DESC, r.id DESC
        LIMIT 1
        """,
        (supermarket_id,),
    ).fetchone()
    return None if row is None else _run_from_row(row)


def _overview_for_slug(conn: sqlite3.Connection, slug: str) -> SupermarketOverview:
    """Build the overview for one registered slug, tolerating an empty catalog."""
    is_physical = slug.endswith("-physical")
    lookup_slug = slug.removesuffix("-physical") if is_physical else slug
    supermarket = conn.execute(
        "SELECT id, name FROM supermarkets WHERE slug = ?", (lookup_slug,)
    ).fetchone()
    if supermarket is None:
        return SupermarketOverview(
            slug=slug,
            name=_display_name(slug),
            stores=0,
            categories=0,
            products=0,
            active_offers=0,
            last_run=None,
        )

    supermarket_id = int(supermarket["id"])
    stores = conn.execute(
        "SELECT COUNT(*) AS total FROM stores WHERE supermarket_id = ?",
        (supermarket_id,),
    ).fetchone()["total"]
    products = conn.execute(
        "SELECT COUNT(*) AS total FROM products WHERE supermarket_id = ?",
        (supermarket_id,),
    ).fetchone()["total"]
    channel_clause = "AND o.channel = 'physical'" if is_physical else ""
    offers = conn.execute(
        f"""
        SELECT
            COUNT(*) AS offers,
            COUNT(DISTINCT p.category_id) AS categories
        FROM offers o
        JOIN products p ON p.id = o.product_id
        WHERE p.supermarket_id = ? AND o.is_active = 1 {channel_clause}
        """,
        (supermarket_id,),
    ).fetchone()
    coverage = conn.execute(
        f"""
        SELECT
            COUNT(*) AS active_products,
            SUM(CASE WHEN p.ean IS NOT NULL THEN 1 ELSE 0 END) AS with_ean,
            SUM(CASE WHEN p.image_url IS NOT NULL THEN 1 ELSE 0 END) AS with_image,
            SUM(
                CASE WHEN p.brand IS NOT NULL AND TRIM(p.brand) != '' THEN 1 ELSE 0 END
            ) AS with_brand,
            SUM(
                CASE
                    WHEN p.image_url IS NOT NULL AND p.image_url NOT LIKE '/api/media/%'
                    THEN 1
                    ELSE 0
                END
            ) AS image_source_online,
            SUM(
                CASE WHEN p.image_url LIKE '/api/media/%' THEN 1 ELSE 0 END
            ) AS image_source_crop,
            SUM(
                CASE WHEN EXISTS (
                    SELECT 1 FROM product_normalizations pn WHERE pn.product_id = p.id
                ) THEN 1 ELSE 0 END
            ) AS standardized
        FROM products p
        WHERE p.supermarket_id = ?
          AND EXISTS (
              SELECT 1 FROM offers o
              WHERE o.product_id = p.id AND o.is_active = 1 {channel_clause}
          )
        """,
        (supermarket_id,),
    ).fetchone()
    ref_count = conn.execute(
        "SELECT COUNT(*) AS total FROM catalog_reference WHERE supermarket_slug = ?",
        (lookup_slug,),
    ).fetchone()["total"]
    active_rows = conn.execute(
        f"""
        SELECT p.name, p.brand, p.unit, c.name AS category_name
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.supermarket_id = ?
          AND EXISTS (
              SELECT 1 FROM offers o
              WHERE o.product_id = p.id AND o.is_active = 1 {channel_clause}
          )
        """,
        (supermarket_id,),
    ).fetchall()
    ean_eligible = sum(
        1
        for r in active_rows
        if is_ean_expected(str(r["name"]), r["brand"], str(r["unit"]), r["category_name"])
    )

    display_name = (
        f"{supermarket['name']} (Physical)" if is_physical else str(supermarket["name"])
    )
    return SupermarketOverview(
        slug=slug,
        name=display_name,
        stores=int(stores),
        categories=int(offers["categories"]),
        products=int(products),
        active_offers=int(offers["offers"]),
        last_run=_latest_run(conn, supermarket_id),
        active_products=int(coverage["active_products"] or 0),
        active_ean_eligible=ean_eligible,
        active_with_ean=int(coverage["with_ean"] or 0),
        active_with_image=int(coverage["with_image"] or 0),
        active_with_brand=int(coverage["with_brand"] or 0),
        image_source_online=int(coverage["image_source_online"] or 0),
        image_source_crop=int(coverage["image_source_crop"] or 0),
        active_standardized=int(coverage["standardized"] or 0),
        catalog_reference_count=int(ref_count or 0),
    )


def primary_supermarket_slugs() -> list[str]:
    """Return registered collector slugs excluding auxiliary `-physical` collectors."""
    return [slug for slug in registered_slugs() if not slug.endswith("-physical")]


def list_overviews(conn: sqlite3.Connection) -> list[SupermarketOverview]:
    """Return one overview per registered collector, in alphabetical order."""
    return [_overview_for_slug(conn, slug) for slug in registered_slugs()]


def _global_last_run(conn: sqlite3.Connection) -> ScrapeRunRecord | None:
    """Return the most recent scrape run across every supermarket."""
    row = conn.execute(
        """
        SELECT
            r.id,
            s.slug AS supermarket_slug,
            r.store_id,
            r.started_at,
            r.finished_at,
            r.status,
            r.items_found,
            r.items_new,
            r.items_updated,
            r.error
        FROM scrape_runs r
        JOIN supermarkets s ON s.id = r.supermarket_id
        ORDER BY r.started_at DESC, r.id DESC
        LIMIT 1
        """
    ).fetchone()
    return None if row is None else _run_from_row(row)


def global_overview(conn: sqlite3.Connection) -> SupermarketOverview:
    """Return catalog totals across every supermarket."""
    counts = catalog_counts(conn)
    coverage = conn.execute(
        """
        SELECT
            COUNT(*) AS active_products,
            SUM(CASE WHEN p.ean IS NOT NULL THEN 1 ELSE 0 END) AS with_ean,
            SUM(CASE WHEN p.image_url IS NOT NULL THEN 1 ELSE 0 END) AS with_image,
            SUM(
                CASE WHEN p.brand IS NOT NULL AND TRIM(p.brand) != '' THEN 1 ELSE 0 END
            ) AS with_brand,
            SUM(
                CASE
                    WHEN p.image_url IS NOT NULL AND p.image_url NOT LIKE '/api/media/%'
                    THEN 1
                    ELSE 0
                END
            ) AS image_source_online,
            SUM(
                CASE WHEN p.image_url LIKE '/api/media/%' THEN 1 ELSE 0 END
            ) AS image_source_crop,
            SUM(
                CASE WHEN EXISTS (
                    SELECT 1 FROM product_normalizations pn WHERE pn.product_id = p.id
                ) THEN 1 ELSE 0 END
            ) AS standardized
        FROM products p
        WHERE EXISTS (
            SELECT 1 FROM offers o WHERE o.product_id = p.id AND o.is_active = 1
        )
        """
    ).fetchone()
    ref_count = conn.execute("SELECT COUNT(*) AS total FROM catalog_reference").fetchone()["total"]
    active_rows = conn.execute(
        """
        SELECT p.name, p.brand, p.unit, c.name AS category_name
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE EXISTS (
            SELECT 1 FROM offers o WHERE o.product_id = p.id AND o.is_active = 1
        )
        """
    ).fetchall()
    ean_eligible = sum(
        1
        for r in active_rows
        if is_ean_expected(str(r["name"]), r["brand"], str(r["unit"]), r["category_name"])
    )
    return SupermarketOverview(
        slug=None,
        name="Todos",
        stores=counts["stores"],
        categories=counts["categories"],
        products=counts["products"],
        active_offers=counts["active_offers"],
        last_run=_global_last_run(conn),
        active_products=int(coverage["active_products"] or 0),
        active_ean_eligible=ean_eligible,
        active_with_ean=int(coverage["with_ean"] or 0),
        active_with_image=int(coverage["with_image"] or 0),
        active_with_brand=int(coverage["with_brand"] or 0),
        image_source_online=int(coverage["image_source_online"] or 0),
        image_source_crop=int(coverage["image_source_crop"] or 0),
        active_standardized=int(coverage["standardized"] or 0),
        catalog_reference_count=int(ref_count or 0),
    )
