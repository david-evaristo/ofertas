"""On-demand Jaú Serve catalog synchronization via product detail pages."""

from __future__ import annotations

import asyncio
import logging
import random
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

import httpx

from app.collectors.base import MISSING_ROBOTS_STATUSES, RobotsPolicy, unrestricted_robots
from app.config import Settings
from app.persistence.repositories import CategoryRepository
from app.processing.categories import category_from_paths
from app.processing.jauserve_pdp import parse_jauserve_pdp_html
from app.processing.savegnago_sitemap import PdpMetadata, validate_pdp_against_product
from app.services.catalog_reference import apply_pdp_to_product, upsert_reference_entry

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[[str], None]

GENERIC_CATEGORY_SLUGS = frozenset({"promocoes-e-ofertas"})
"""Category slugs that carry no product information and may be replaced."""


def _emit_log(message: str, on_log: LogCallback | None) -> None:
    """Log an informational message and forward it to the optional UI log callback."""
    logger.info("%s", message)
    if on_log is not None:
        on_log(message)


@dataclass
class JauserveCatalogSyncReport:
    """Summary of one Jaú Serve product detail page synchronization run."""

    products_checked: int = 0
    already_in_reference: int = 0
    queued: int = 0
    robots_skipped: int = 0
    pdp_fetched: int = 0
    pdp_failed: int = 0
    pdp_rejected: int = 0
    reference_upserted: int = 0
    products_updated: int = 0
    brand_added: int = 0
    ean_added: int = 0
    image_added: int = 0
    category_added: int = 0
    dry_run: bool = False


async def _load_robots_policy(
    client: httpx.AsyncClient,
    base_url: str,
    user_agent: str,
) -> RobotsPolicy:
    """Fetch and parse `robots.txt`, treating a missing file as unrestricted."""
    robots_url = f"{base_url.rstrip('/')}/robots.txt"
    response = await client.get(robots_url)
    if response.status_code in MISSING_ROBOTS_STATUSES:
        return unrestricted_robots(user_agent)
    response.raise_for_status()
    return RobotsPolicy(response.text, user_agent)


def _product_url(base_url: str, external_id: str) -> str:
    """Build the canonical product detail page URL for a product id."""
    return f"{base_url.rstrip('/')}/{external_id}.html"


def _category_to_apply(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    meta: PdpMetadata,
) -> tuple[str, str] | None:
    """Return the leaf category to write when the current one is generic.

    The storefront only exposes a generic promotion category, so the PDP
    breadcrumb is applied only when the product has no category or when its
    category is one of `GENERIC_CATEGORY_SLUGS`.
    """
    if meta.category_path is None:
        return None
    name, slug = category_from_paths([meta.category_path])
    if slug in GENERIC_CATEGORY_SLUGS:
        return None
    current_id = row["category_id"]
    if current_id is None:
        return (name, slug)
    current = conn.execute(
        "SELECT slug FROM categories WHERE id = ?",
        (current_id,),
    ).fetchone()
    if current is None or str(current["slug"]) not in GENERIC_CATEGORY_SLUGS:
        return None
    return (name, slug)


def _select_target_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return active online products that still miss EAN, image, or brand."""
    return conn.execute(
        """
        SELECT
            p.id,
            p.supermarket_id,
            p.name,
            p.brand,
            p.unit,
            p.base_unit,
            p.base_quantity,
            p.ean,
            p.image_url,
            p.external_id,
            p.sku_id,
            p.category_id
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE s.slug = 'jauserve'
          AND p.external_id IS NOT NULL
          AND (p.ean IS NULL OR p.image_url IS NULL OR p.brand IS NULL)
          AND EXISTS (
              SELECT 1 FROM offers o
              WHERE o.product_id = p.id
                AND o.is_active = 1
                AND o.channel = 'online'
          )
        ORDER BY p.id ASC
        """
    ).fetchall()


def _known_product_urls(conn: sqlite3.Connection) -> set[str]:
    """Return the product URLs already stored for Jaú Serve in `catalog_reference`."""
    return {
        str(row["product_url"])
        for row in conn.execute(
            """
            SELECT product_url
            FROM catalog_reference
            WHERE supermarket_slug = 'jauserve' AND product_url IS NOT NULL
            """
        ).fetchall()
    }


async def sync_jauserve_catalog(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    http_client: httpx.AsyncClient | None = None,
    on_progress: ProgressCallback | None = None,
    on_log: LogCallback | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> JauserveCatalogSyncReport:
    """Synchronize `catalog_reference` from Jaú Serve product detail pages."""
    target_rows = _select_target_rows(conn)
    report = JauserveCatalogSyncReport(
        products_checked=len(target_rows),
        dry_run=dry_run,
    )
    if not target_rows:
        _emit_log("Catalog sync: no active Jau Serve products missing metadata", on_log)
        return report

    base_url = settings.jauserve_base_url.rstrip("/")
    known_urls = _known_product_urls(conn)
    fetch_queue: list[tuple[sqlite3.Row, str]] = []
    queued_urls: set[str] = set()
    for row in target_rows:
        product_url = _product_url(base_url, str(row["external_id"]))
        if product_url in known_urls:
            report.already_in_reference += 1
            continue
        if product_url in queued_urls:
            continue
        queued_urls.add(product_url)
        fetch_queue.append((row, product_url))

    max_fetches = limit if limit is not None else settings.jauserve_pdp_max_fetches
    to_fetch = fetch_queue[: max(0, max_fetches)]
    report.queued = len(to_fetch)
    _emit_log(
        f"Catalog sync: checked={report.products_checked}, "
        f"already_known={report.already_in_reference}, to_fetch={len(to_fetch)}",
        on_log,
    )
    if dry_run or not to_fetch:
        return report

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        headers={"User-Agent": settings.scraper_user_agent},
        timeout=httpx.Timeout(settings.scraper_timeout_ms / 1000.0),
        follow_redirects=True,
        transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
    )
    try:
        policy = await _load_robots_policy(
            client,
            base_url,
            settings.scraper_user_agent,
        )
        allowed = [
            (row, product_url)
            for row, product_url in to_fetch
            if policy.can_fetch(product_url)
        ]
        report.robots_skipped = len(to_fetch) - len(allowed)
        if report.robots_skipped:
            _emit_log(
                f"Skipped {report.robots_skipped} PDP(s) disallowed by robots.txt",
                on_log,
            )
        to_fetch = allowed
        total = len(to_fetch)
        batch_size = max(1, settings.jauserve_pdp_batch_size)
        semaphore = asyncio.Semaphore(max(1, settings.jauserve_pdp_max_concurrency))
        completed = 0

        async def _fetch_one(
            row: sqlite3.Row,
            product_url: str,
        ) -> tuple[int, sqlite3.Row, PdpMetadata] | None:
            nonlocal completed
            if should_stop is not None and should_stop():
                return None
            async with semaphore:
                if should_stop is not None and should_stop():
                    return None
                if settings.jauserve_pdp_max_delay_seconds > 0:
                    delay = random.uniform(
                        settings.jauserve_pdp_min_delay_seconds,
                        settings.jauserve_pdp_max_delay_seconds,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                try:
                    resp = await client.get(product_url)
                    resp.raise_for_status()
                except Exception as exc:  # noqa: BLE001 - continue remaining PDPs
                    report.pdp_failed += 1
                    completed += 1
                    logger.warning(
                        "[%d/%d] Failed to fetch PDP %s: %s",
                        completed,
                        total,
                        product_url,
                        exc,
                    )
                    if on_progress is not None:
                        on_progress(completed, total, f"[{completed}/{total}] {product_url}")
                    if on_log is not None:
                        on_log(f"[{completed}/{total}] {product_url} -> fetch failed")
                    return None

                report.pdp_fetched += 1
                meta = parse_jauserve_pdp_html(resp.text, product_url)
                completed += 1
                if on_progress is not None:
                    on_progress(completed, total, f"[{completed}/{total}] {product_url}")
                if meta is None:
                    report.pdp_failed += 1
                    logger.warning(
                        "[%d/%d] Could not parse metadata from PDP %s",
                        completed,
                        total,
                        product_url,
                    )
                    if on_log is not None:
                        on_log(f"[{completed}/{total}] {product_url} -> parse failed")
                    return None
                return (completed, row, meta)

        for offset in range(0, total, batch_size):
            if should_stop is not None and should_stop():
                _emit_log(
                    f"Catalog sync stopped by caller at {completed}/{total}",
                    on_log,
                )
                break
            batch = to_fetch[offset : offset + batch_size]
            batch_results = await asyncio.gather(
                *(_fetch_one(row, product_url) for row, product_url in batch)
            )
            for item in batch_results:
                if item is None:
                    continue
                item_index, row, meta = item
                upsert_reference_entry(
                    conn,
                    meta,
                    supermarket_slug="jauserve",
                    source="jauserve_pdp",
                )
                report.reference_upserted += 1
                validation = validate_pdp_against_product(
                    product_name=str(row["name"]),
                    product_brand=row["brand"],
                    product_unit=str(row["unit"]),
                    product_base_unit=row["base_unit"],
                    product_base_quantity=(
                        None
                        if row["base_quantity"] is None
                        else Decimal(str(row["base_quantity"]))
                    ),
                    pdp=meta,
                    supermarket_slug="jauserve",
                )
                if not validation.is_valid:
                    report.pdp_rejected += 1
                    logger.info(
                        "Rejected PDP %s for product %s (%s): %s",
                        meta.product_url,
                        row["id"],
                        row["name"],
                        validation.reason,
                    )
                    _emit_log(
                        f"[{item_index}/{total}] {meta.product_url} -> "
                        f"rejected ({validation.reason})",
                        on_log,
                    )
                    continue

                category = (
                    _category_to_apply(conn, row, meta)
                    if settings.jauserve_pdp_apply_category
                    else None
                )
                category_id = (
                    CategoryRepository(conn).upsert(*category)
                    if category is not None
                    else None
                )
                application = apply_pdp_to_product(
                    conn,
                    row,
                    meta,
                    category_id=category_id,
                )
                if application.updated:
                    report.products_updated += 1
                report.ean_added += int(application.ean_added)
                report.image_added += int(application.image_added)
                report.brand_added += int(application.brand_added)
                report.category_added += int(application.category_added)
                _emit_log(
                    f"[{item_index}/{total}] {meta.product_url} -> "
                    f"brand={meta.brand or '-'}, ean={meta.ean or '-'}, "
                    f"category={meta.category_path or '-'}"
                    f"{' (updated)' if application.updated else ''}",
                    on_log,
                )
            conn.commit()
        return report
    finally:
        if owns_client:
            await client.aclose()
