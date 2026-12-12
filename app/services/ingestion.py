"""End-to-end ingestion orchestration with scrape run auditing."""

import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from time import monotonic

from pydantic import ValidationError

from app.collectors.base import SupermarketCollector
from app.collectors.registry import get_collector
from app.config import Settings, get_settings
from app.domain.exceptions import ParserError
from app.domain.schemas import RawOffer
from app.persistence.repositories import (
    ProductRepository,
    ScrapeRunRepository,
    ScrapeRunStatus,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.normalizer import normalize_offer

logger = logging.getLogger(__name__)

DEFAULT_CITY = "Sao Carlos"

_DISPLAY_NAMES = {"jauserve": "Jau Serve", "supertonin": "Super Tonin"}


@dataclass(frozen=True)
class IngestionReport:
    """Outcome of one collection run and its persistence."""

    supermarket_slug: str
    store_region_key: str | None
    run_id: int
    status: ScrapeRunStatus
    items_found: int
    items_new: int
    items_updated: int
    items_deactivated: int
    parse_errors: int


def _display_name(slug: str) -> str:
    """Build a human-readable supermarket name from its slug."""
    mapped = _DISPLAY_NAMES.get(slug)
    if mapped is not None:
        return mapped
    return slug.replace("-", " ").replace("_", " ").title()


def _region_keys(slug: str, settings: Settings) -> list[str | None]:
    """Return the configured store region keys for a supermarket slug."""
    if slug == "savegnago":
        return [settings.savegnago_cep]
    if slug == "jauserve":
        postcodes = settings.jauserve_postcodes
        return list(postcodes) if postcodes else [None]
    if slug == "supertonin":
        cd_ids = settings.supertonin_cd_ids
        return [f"cd-{cd_id}" for cd_id in cd_ids] if cd_ids else [None]
    return [None]


def ensure_catalog_entry(
    conn: sqlite3.Connection,
    slug: str,
    *,
    website: str,
    region_keys: Sequence[str | None],
    city: str = DEFAULT_CITY,
) -> tuple[int, list[tuple[str | None, int | None]]]:
    """Upsert the supermarket and its regional stores, returning their ids."""
    name = _display_name(slug)
    supermarket_id = SupermarketRepository(conn).upsert(
        slug=slug,
        name=name,
        website=website,
        city=city,
    )

    stores: list[tuple[str | None, int | None]] = []
    for region_key in region_keys:
        store_id = None
        if region_key is not None:
            store_name = f"{name} {city}"
            if len(region_keys) > 1:
                store_name = f"{store_name} ({region_key})"
            store_id = StoreRepository(conn).upsert(
                supermarket_id=supermarket_id,
                region_key=region_key,
                name=store_name,
                city=city,
            )
        stores.append((region_key, store_id))
    return supermarket_id, stores


def _group_offers_by_region(
    raw_offers: Sequence[RawOffer],
    region_keys: Sequence[str | None],
) -> dict[str | None, list[RawOffer]]:
    """Split collected offers by their store region, defaulting to the first one."""
    grouped: dict[str | None, list[RawOffer]] = {key: [] for key in region_keys}
    primary = region_keys[0]
    for raw in raw_offers:
        key = raw.store_region_key if raw.store_region_key is not None else primary
        if key not in grouped:
            logger.warning(
                "Offer region %r is not configured; assigning it to %r",
                key,
                primary,
            )
            key = primary
        grouped[key].append(raw)
    return grouped


def _merge_reports(
    supermarket_slug: str,
    region_key: str | None,
    reports: Sequence[IngestionReport],
) -> IngestionReport:
    """Aggregate one report per store into the report returned to the caller."""
    status: ScrapeRunStatus = "success"
    if any(report.status == "partial" for report in reports):
        status = "partial"

    return IngestionReport(
        supermarket_slug=supermarket_slug,
        store_region_key=region_key,
        run_id=reports[0].run_id,
        status=status,
        items_found=sum(report.items_found for report in reports),
        items_new=sum(report.items_new for report in reports),
        items_updated=sum(report.items_updated for report in reports),
        items_deactivated=sum(report.items_deactivated for report in reports),
        parse_errors=sum(report.parse_errors for report in reports),
    )


def _apply_region_key(raw: RawOffer, region_key: str | None) -> RawOffer:
    """Fill a missing store region key with the configured region."""
    if region_key is None or raw.store_region_key is not None:
        return raw
    return raw.model_copy(update={"store_region_key": region_key})


def ingest_raw_offers(
    conn: sqlite3.Connection,
    raw_offers: Sequence[RawOffer],
    *,
    supermarket_slug: str,
    store_region_key: str | None,
    supermarket_id: int,
    store_id: int | None,
    run_id: int,
    complete: bool = True,
) -> IngestionReport:
    """Normalize and persist raw offers, then close the scrape run.

    Offers that cannot be normalized are skipped and counted as parse errors.
    When the collection is incomplete, missing offers are not deactivated to
    avoid retiring valid catalog entries; the run is marked `partial`.
    """
    products = ProductRepository(conn)
    runs = ScrapeRunRepository(conn)
    started = monotonic()

    logger.info(
        "Persisting %d raw offers into the catalog (region=%s)",
        len(raw_offers),
        store_region_key,
    )
    seen_product_ids: list[int] = []
    category_cache: dict[str, int] = {}
    product_cache: dict[tuple[str, str], int] = {}
    items_new = 0
    items_updated = 0
    parse_errors = 0
    normalize_seconds = 0.0
    persist_seconds = 0.0

    for index, raw in enumerate(raw_offers, start=1):
        candidate = _apply_region_key(raw, store_region_key)
        try:
            norm_started = monotonic()
            offer = normalize_offer(candidate)
            normalize_seconds += monotonic() - norm_started
        except (ParserError, ValidationError) as exc:
            parse_errors += 1
            logger.warning("Skipping invalid offer %r: %s", candidate.name, exc)
            continue

        db_started = monotonic()
        result = products.upsert_offer(
            offer,
            supermarket_id=supermarket_id,
            store_id=store_id,
            store_id_resolved=True,
            category_cache=category_cache,
            product_cache=product_cache,
        )
        persist_seconds += monotonic() - db_started
        seen_product_ids.append(result.product_id)
        if result.product_created:
            items_new += 1
            logger.debug("Inserted new product %r (id=%d)", offer.name, result.product_id)
        else:
            items_updated += 1
            logger.debug("Updated product %r (id=%d)", offer.name, result.product_id)

        if index % 10 == 0 or index == len(raw_offers):
            logger.info(
                "Persisted %d/%d raw offers (%d new, %d updated, %d invalid)",
                index,
                len(raw_offers),
                items_new,
                items_updated,
                parse_errors,
            )

    deactivate_started = monotonic()
    if complete:
        items_deactivated = products.deactivate_missing_offers(
            supermarket_id,
            store_id,
            seen_product_ids,
        )
    else:
        items_deactivated = 0
        logger.warning(
            "Collection is incomplete; skipping offer deactivation for %s (region=%s)",
            supermarket_slug,
            store_region_key,
        )
    deactivate_seconds = monotonic() - deactivate_started

    errors: list[str] = []
    if parse_errors:
        errors.append(f"{parse_errors} raw offer(s) failed normalization")
    if not complete:
        errors.append("incomplete collection; deactivation skipped")

    status: ScrapeRunStatus = "success" if not errors else "partial"
    error = "; ".join(errors) if errors else None

    runs.finish(
        run_id,
        status=status,
        items_found=len(raw_offers),
        items_new=items_new,
        items_updated=items_updated,
        error=error,
    )

    elapsed = monotonic() - started
    logger.info(
        "Ingestion finished for %s (region=%s): status=%s found=%d new=%d updated=%d "
        "deactivated=%d invalid=%d elapsed=%.2fs normalize=%.2fs persist=%.2fs deactivate=%.2fs",
        supermarket_slug,
        store_region_key,
        status,
        len(raw_offers),
        items_new,
        items_updated,
        items_deactivated,
        parse_errors,
        elapsed,
        normalize_seconds,
        persist_seconds,
        deactivate_seconds,
    )

    return IngestionReport(
        supermarket_slug=supermarket_slug,
        store_region_key=store_region_key,
        run_id=run_id,
        status=status,
        items_found=len(raw_offers),
        items_new=items_new,
        items_updated=items_updated,
        items_deactivated=items_deactivated,
        parse_errors=parse_errors,
    )


async def run_collection(
    conn: sqlite3.Connection,
    slug: str,
    *,
    settings: Settings | None = None,
    collector: SupermarketCollector | None = None,
) -> IngestionReport:
    """Run a collector and persist its offers, auditing the whole execution.

    Collector failures roll back any uncommitted catalog writes, mark the
    scrape run as `failed`, commit that audit record, and re-raise the error.
    """
    settings = settings or get_settings()
    collector = collector or get_collector(slug, settings)
    region_keys = _region_keys(slug, settings)
    total_started = monotonic()

    logger.info("Starting collection for %s at %s", slug, collector.base_url)
    catalog_started = monotonic()
    supermarket_id, stores = ensure_catalog_entry(
        conn,
        slug,
        website=collector.base_url,
        region_keys=region_keys,
    )
    logger.info(
        "Catalog ready for %s: supermarket_id=%d regions=%s elapsed=%.2fs",
        slug,
        supermarket_id,
        [region_key for region_key, _ in stores],
        monotonic() - catalog_started,
    )

    runs = ScrapeRunRepository(conn)
    run_ids = [runs.start(supermarket_id, store_id) for _, store_id in stores]
    conn.commit()
    logger.info("Created scrape run(s): %s", run_ids)

    try:
        collect_started = monotonic()
        raw_offers = await collector.collect()
        collect_seconds = monotonic() - collect_started
        logger.info(
            "Collected %d raw offers from %s in %.2fs",
            len(raw_offers),
            slug,
            collect_seconds,
        )

        group_started = monotonic()
        grouped = _group_offers_by_region(raw_offers, region_keys)
        reports: list[IngestionReport] = []
        persist_started = monotonic()
        for (region_key, store_id), run_id in zip(stores, run_ids, strict=True):
            reports.append(
                ingest_raw_offers(
                    conn,
                    grouped[region_key],
                    supermarket_slug=slug,
                    store_region_key=region_key,
                    supermarket_id=supermarket_id,
                    store_id=store_id,
                    run_id=run_id,
                    complete=collector.complete,
                )
            )
        persist_seconds = monotonic() - persist_started
        conn.commit()
        report = _merge_reports(slug, region_keys[0], reports)
        logger.info(
            "Collection pipeline finished for %s: status=%s total=%.2fs collect=%.2fs "
            "group=%.2fs persist=%.2fs",
            slug,
            report.status,
            monotonic() - total_started,
            collect_seconds,
            monotonic() - group_started,
            persist_seconds,
        )
        return report
    except Exception as exc:  # noqa: BLE001 - audit any failure before re-raising
        conn.rollback()
        for run_id in run_ids:
            runs.finish(run_id, status="failed", error=str(exc))
        conn.commit()
        logger.exception(
            "Collection run(s) %s for %s failed after %.2fs",
            run_ids,
            slug,
            monotonic() - total_started,
        )
        raise
