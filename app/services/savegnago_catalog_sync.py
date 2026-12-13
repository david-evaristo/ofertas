"""On-demand Savegnago catalog synchronization via official sitemaps and PDPs."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx

from app.collectors.base import RobotsPolicy
from app.config import Settings
from app.processing.measures import extract_measure
from app.processing.normalizer import make_dedup_key
from app.processing.savegnago_sitemap import (
    PdpMetadata,
    build_sitemap_index,
    match_product_to_sitemap,
    parse_pdp_html,
    parse_product_sitemap,
    parse_sitemap_index,
    validate_pdp_against_product,
)
from app.services.catalog_migration import backfill_products_from_reference

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[[str], None]


def _emit_log(message: str, on_log: LogCallback | None) -> None:
    """Log an informational message and forward it to the optional UI log callback."""
    logger.info("%s", message)
    if on_log is not None:
        on_log(message)


@dataclass
class CatalogSyncReport:
    """Summary of one Savegnago sitemap catalog synchronization run."""

    sitemap_urls_loaded: int = 0
    products_checked: int = 0
    sitemap_matched: int = 0
    sitemap_ambiguous: int = 0
    sitemap_not_found: int = 0
    already_in_reference: int = 0
    pdp_fetched: int = 0
    pdp_failed: int = 0
    pdp_rejected: int = 0
    reference_upserted: int = 0
    products_updated: int = 0
    dry_run: bool = False


def get_sitemap_cache_age_seconds(cache_path: Path) -> float | None:
    """Return the age in seconds of the cached sitemap JSON, or None if unavailable."""
    if not cache_path.exists():
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    fetched_at_raw = payload.get("fetched_at")
    if not isinstance(fetched_at_raw, str):
        return None
    try:
        fetched_at = datetime.fromisoformat(fetched_at_raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - fetched_at).total_seconds())


def _read_cached_sitemap(cache_path: Path, ttl_hours: int) -> list[str] | None:
    """Return cached sitemap URLs when present and younger than `ttl_hours`."""
    age_seconds = get_sitemap_cache_age_seconds(cache_path)
    if age_seconds is None or age_seconds > ttl_hours * 3600:
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    urls = payload.get("urls")
    if not isinstance(urls, list):
        return None
    return [str(u) for u in urls if isinstance(u, str) and u.strip()]


def _write_cached_sitemap(cache_path: Path, urls: list[str]) -> None:
    """Persist fetched sitemap URLs with a UTC timestamp."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "fetched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "urls": urls,
    }
    cache_path.write_text(json.dumps(payload), encoding="utf-8")


async def _fetch_robots_policy(
    client: httpx.AsyncClient,
    base_url: str,
    user_agent: str,
) -> RobotsPolicy:
    """Fetch and parse `robots.txt` for `base_url`."""
    robots_url = f"{base_url.rstrip('/')}/robots.txt"
    response = await client.get(robots_url)
    response.raise_for_status()
    return RobotsPolicy(response.text, user_agent)


async def _load_or_fetch_sitemap_urls(
    client: httpx.AsyncClient,
    settings: Settings,
    policy: RobotsPolicy,
    *,
    refresh_sitemap: bool = False,
) -> list[str]:
    """Return Savegnago product `/p` URLs from cache or official sitemaps."""
    if not refresh_sitemap:
        cached = _read_cached_sitemap(
            settings.savegnago_sitemap_cache_path,
            settings.savegnago_sitemap_ttl_hours,
        )
        if cached is not None:
            logger.info(
                "Loaded %d Savegnago sitemap URLs from cache %s",
                len(cached),
                settings.savegnago_sitemap_cache_path,
            )
            return cached

    base_url = settings.savegnago_base_url.rstrip("/")
    index_url = f"{base_url}/sitemap.xml"
    sitemap_urls: list[str] = []
    if policy.can_fetch(index_url):
        resp = await client.get(index_url)
        if resp.is_success:
            sitemap_urls = parse_sitemap_index(resp.text)

    if not sitemap_urls:
        sitemap_urls = [f"{base_url}/sitemap/product-{i}.xml" for i in range(12)]

    all_pdp_urls: list[str] = []
    seen: set[str] = set()
    for sm_url in sitemap_urls:
        if not policy.can_fetch(sm_url):
            logger.warning("Skipping sitemap disallowed by robots.txt: %s", sm_url)
            continue
        resp = await client.get(sm_url)
        if not resp.is_success:
            logger.warning("Failed to fetch sitemap %s: HTTP %d", sm_url, resp.status_code)
            continue
        for pdp_url in parse_product_sitemap(resp.text):
            if pdp_url not in seen:
                seen.add(pdp_url)
                all_pdp_urls.append(pdp_url)

    if all_pdp_urls:
        _write_cached_sitemap(settings.savegnago_sitemap_cache_path, all_pdp_urls)
        logger.info(
            "Fetched and cached %d Savegnago product URLs from %d sitemaps",
            len(all_pdp_urls),
            len(sitemap_urls),
        )
    return all_pdp_urls


def _upsert_reference_entry(conn: sqlite3.Connection, meta: PdpMetadata) -> None:
    """Insert or update one `catalog_reference` row from PDP metadata."""
    dedup_key = make_dedup_key(meta.name, meta.brand, meta.unit)
    measure = extract_measure(meta.name, meta.unit)
    base_unit = measure.base_unit if measure is not None else None
    base_quantity = float(measure.base_quantity) if measure is not None else None

    conn.execute(
        """
        INSERT INTO catalog_reference (
            supermarket_slug,
            external_id,
            ean,
            name,
            brand,
            unit,
            base_unit,
            base_quantity,
            image_url,
            product_url,
            category_path,
            dedup_key,
            source,
            updated_at
        ) VALUES (
            'savegnago', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'sitemap_pdp',
            strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        )
        ON CONFLICT(supermarket_slug, dedup_key) DO UPDATE SET
            external_id = COALESCE(excluded.external_id, catalog_reference.external_id),
            ean = COALESCE(excluded.ean, catalog_reference.ean),
            brand = COALESCE(excluded.brand, catalog_reference.brand),
            base_unit = COALESCE(excluded.base_unit, catalog_reference.base_unit),
            base_quantity = COALESCE(excluded.base_quantity, catalog_reference.base_quantity),
            image_url = COALESCE(excluded.image_url, catalog_reference.image_url),
            product_url = COALESCE(excluded.product_url, catalog_reference.product_url),
            category_path = COALESCE(excluded.category_path, catalog_reference.category_path),
            source = excluded.source,
            updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        """,
        (
            meta.external_id,
            meta.ean,
            meta.name,
            meta.brand,
            meta.unit,
            base_unit,
            base_quantity,
            meta.image_url,
            meta.product_url,
            meta.category_path,
            dedup_key,
        ),
    )


def _apply_pdp_to_product(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    meta: PdpMetadata,
) -> bool:
    """Update missing metadata on a matched `products` row safely."""
    product_id = int(row["id"])
    supermarket_id = int(row["supermarket_id"])
    new_ean = meta.ean if row["ean"] is None and meta.ean is not None else None
    new_image = (
        meta.image_url if row["image_url"] is None and meta.image_url is not None else None
    )
    new_sku = meta.sku_id if row["sku_id"] is None and meta.sku_id is not None else None
    new_brand = meta.brand if row["brand"] is None and meta.brand is not None else None

    new_external_id: str | None = None
    if row["external_id"] is None and meta.external_id is not None:
        conflict = conn.execute(
            """
            SELECT 1 FROM products
            WHERE supermarket_id = ? AND external_id = ? AND id != ?
            """,
            (supermarket_id, meta.external_id, product_id),
        ).fetchone()
        if conflict is None:
            new_external_id = meta.external_id

    if not any((new_ean, new_image, new_sku, new_brand, new_external_id)):
        return False

    conn.execute(
        """
        UPDATE products
        SET ean = COALESCE(ean, ?),
            image_url = COALESCE(image_url, ?),
            sku_id = COALESCE(sku_id, ?),
            brand = COALESCE(brand, ?),
            external_id = COALESCE(external_id, ?),
            enrichment_status = CASE
                WHEN COALESCE(ean, ?) IS NOT NULL THEN 'matched'
                ELSE enrichment_status
            END,
            enriched_at = CASE
                WHEN COALESCE(ean, ?) IS NOT NULL
                    THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                ELSE enriched_at
            END,
            updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        WHERE id = ?
        """,
        (
            new_ean,
            new_image,
            new_sku,
            new_brand,
            new_external_id,
            new_ean,
            new_ean,
            product_id,
        ),
    )
    return True


async def sync_savegnago_catalog(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    limit: int | None = None,
    refresh_sitemap: bool = False,
    dry_run: bool = False,
    http_client: httpx.AsyncClient | None = None,
    on_progress: ProgressCallback | None = None,
    on_log: LogCallback | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> CatalogSyncReport:
    """Synchronize `catalog_reference` from Savegnago sitemaps for missing active products."""
    target_rows = conn.execute(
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
            p.sku_id
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE s.slug = 'savegnago'
          AND (p.ean IS NULL OR p.image_url IS NULL)
          AND EXISTS (
              SELECT 1 FROM offers o WHERE o.product_id = p.id AND o.is_active = 1
          )
        ORDER BY p.id ASC
        """
    ).fetchall()

    report = CatalogSyncReport(
        products_checked=len(target_rows),
        dry_run=dry_run,
    )
    if not target_rows:
        _emit_log("Catalog sync: no active Savegnago products missing EAN or image", on_log)
        return report

    known_urls = {
        str(row["product_url"])
        for row in conn.execute(
            """
            SELECT product_url
            FROM catalog_reference
            WHERE supermarket_slug = 'savegnago' AND product_url IS NOT NULL
            """
        ).fetchall()
    }
    _emit_log(
        f"Catalog sync started (pending={len(target_rows)}, known_urls={len(known_urls)})",
        on_log,
    )

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        headers={"User-Agent": settings.scraper_user_agent},
        timeout=httpx.Timeout(settings.scraper_timeout_ms / 1000.0),
        follow_redirects=True,
        transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
    )
    try:
        policy = await _fetch_robots_policy(
            client,
            settings.savegnago_base_url,
            settings.scraper_user_agent,
        )
        sitemap_urls = await _load_or_fetch_sitemap_urls(
            client,
            settings,
            policy,
            refresh_sitemap=refresh_sitemap,
        )
        report.sitemap_urls_loaded = len(sitemap_urls)
        if not sitemap_urls:
            return report

        entries = build_sitemap_index(sitemap_urls)
        fetch_queue: list[tuple[sqlite3.Row, str]] = []
        queued_urls: set[str] = set()

        for row in target_rows:
            match = match_product_to_sitemap(
                name=str(row["name"]),
                brand=row["brand"],
                unit=str(row["unit"]),
                base_unit=row["base_unit"],
                base_quantity=(
                    None
                    if row["base_quantity"] is None
                    else Decimal(str(row["base_quantity"]))
                ),
                entries=entries,
            )
            if match.status == "ambiguous":
                report.sitemap_ambiguous += 1
                continue
            if match.status == "not_found" or match.entry is None:
                report.sitemap_not_found += 1
                continue

            report.sitemap_matched += 1
            pdp_url = match.entry.url
            if pdp_url in known_urls:
                report.already_in_reference += 1
                continue
            if not policy.can_fetch(pdp_url):
                logger.warning("Skipping PDP disallowed by robots.txt: %s", pdp_url)
                continue
            if pdp_url not in queued_urls:
                queued_urls.add(pdp_url)
                fetch_queue.append((row, pdp_url))

        max_fetches = limit if limit is not None else settings.savegnago_pdp_max_fetches
        to_fetch = fetch_queue[:max(0, max_fetches)]
        _emit_log(
            f"Sitemap matching: urls={report.sitemap_urls_loaded}, "
            f"matched={report.sitemap_matched}, ambiguous={report.sitemap_ambiguous}, "
            f"not_found={report.sitemap_not_found}, already_known={report.already_in_reference}, "
            f"to_fetch={len(to_fetch)}",
            on_log,
        )

        if not dry_run and to_fetch:
            total = len(to_fetch)
            batch_size = max(1, settings.savegnago_pdp_batch_size)
            semaphore = asyncio.Semaphore(max(1, settings.savegnago_pdp_max_concurrency))
            completed = 0

            async def _fetch_one(
                row: sqlite3.Row,
                pdp_url: str,
            ) -> tuple[int, sqlite3.Row, PdpMetadata] | None:
                nonlocal completed
                if should_stop is not None and should_stop():
                    return None
                slug = pdp_url.rstrip("/").removesuffix("/p").rsplit("/", 1)[-1]
                async with semaphore:
                    if should_stop is not None and should_stop():
                        return None
                    if settings.savegnago_pdp_max_delay_seconds > 0:
                        delay = random.uniform(
                            settings.savegnago_pdp_min_delay_seconds,
                            settings.savegnago_pdp_max_delay_seconds,
                        )
                        if delay > 0:
                            await asyncio.sleep(delay)
                    try:
                        resp = await client.get(pdp_url)
                        resp.raise_for_status()
                    except Exception as exc:  # noqa: BLE001 - continue remaining PDPs
                        report.pdp_failed += 1
                        completed += 1
                        logger.warning(
                            "[%d/%d] Failed to fetch PDP %s: %s",
                            completed,
                            total,
                            pdp_url,
                            exc,
                        )
                        if on_progress is not None:
                            on_progress(completed, total, f"[{completed}/{total}] {slug}")
                        if on_log is not None:
                            on_log(f"[{completed}/{total}] {slug} -> fetch failed")
                        return None

                    report.pdp_fetched += 1
                    meta = parse_pdp_html(resp.text, pdp_url)
                    completed += 1
                    if on_progress is not None:
                        on_progress(completed, total, f"[{completed}/{total}] {slug}")
                    if meta is None:
                        report.pdp_failed += 1
                        logger.warning(
                            "[%d/%d] Could not parse metadata from PDP %s",
                            completed,
                            total,
                            pdp_url,
                        )
                        if on_log is not None:
                            on_log(f"[{completed}/{total}] {slug} -> parse failed")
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
                    *(_fetch_one(row, pdp_url) for row, pdp_url in batch)
                )
                for item in batch_results:
                    if item is None:
                        continue
                    item_index, row, meta = item
                    _upsert_reference_entry(conn, meta)
                    report.reference_upserted += 1
                    slug = meta.product_url.rstrip("/").removesuffix("/p").rsplit("/", 1)[-1]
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
                            f"[{item_index}/{total}] {slug} -> rejected ({validation.reason})",
                            on_log,
                        )
                        continue
                    updated = _apply_pdp_to_product(conn, row, meta)
                    if updated:
                        report.products_updated += 1
                    _emit_log(
                        f"[{item_index}/{total}] {slug} -> "
                        f"ean={meta.ean or '-'}, image={'yes' if meta.image_url else 'no'}"
                        f"{' (updated)' if updated else ''}",
                        on_log,
                    )
                conn.commit()

        backfill = backfill_products_from_reference(
            conn,
            supermarkets=["savegnago"],
            dry_run=dry_run,
        )
        if not dry_run:
            report.products_updated += backfill.eans_added + backfill.images_added
            conn.commit()
        return report
    finally:
        if owns_client:
            await client.aclose()
