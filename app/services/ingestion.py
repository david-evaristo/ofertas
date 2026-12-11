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
    return slug.replace("-", " ").replace("_", " ").title()


def _region_key(slug: str, settings: Settings) -> str | None:
    """Return the configured store region key for a supermarket slug."""
    if slug == "savegnago":
        return settings.savegnago_cep
    return None


def ensure_catalog_entry(
    conn: sqlite3.Connection,
    slug: str,
    *,
    website: str,
    city: str = DEFAULT_CITY,
    region_key: str | None = None,
) -> tuple[int, int | None]:
    """Upsert the supermarket and its regional store, returning their ids."""
    name = _display_name(slug)
    supermarket_id = SupermarketRepository(conn).upsert(
        slug=slug,
        name=name,
        website=website,
        city=city,
    )

    store_id = None
    if region_key is not None:
        store_id = StoreRepository(conn).upsert(
            supermarket_id=supermarket_id,
            region_key=region_key,
            name=f"{name} {city}",
            city=city,
        )
    return supermarket_id, store_id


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
) -> IngestionReport:
    """Normalize and persist raw offers, then close the scrape run.

    Offers that cannot be normalized are skipped and counted as parse errors;
    the run is marked `partial` in that case and `success` otherwise.
    """
    products = ProductRepository(conn)
    runs = ScrapeRunRepository(conn)
    started = monotonic()

    logger.info("Persisting %d raw offers into the catalog", len(raw_offers))
    seen_product_ids: list[int] = []
    items_new = 0
    items_updated = 0
    parse_errors = 0

    for index, raw in enumerate(raw_offers, start=1):
        candidate = _apply_region_key(raw, store_region_key)
        try:
            offer = normalize_offer(candidate)
        except (ParserError, ValidationError) as exc:
            parse_errors += 1
            logger.warning("Skipping invalid offer %r: %s", candidate.name, exc)
            continue

        result = products.upsert_offer(offer)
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

    items_deactivated = products.deactivate_missing_offers(
        supermarket_id,
        store_id,
        seen_product_ids,
    )

    status: ScrapeRunStatus = "success" if parse_errors == 0 else "partial"
    error = None
    if parse_errors:
        error = f"{parse_errors} raw offer(s) failed normalization"

    runs.finish(
        run_id,
        status=status,
        items_found=len(raw_offers),
        items_new=items_new,
        items_updated=items_updated,
        error=error,
    )

    logger.info(
        "Ingestion finished for %s: status=%s found=%d new=%d updated=%d "
        "deactivated=%d invalid=%d elapsed=%.2fs",
        supermarket_slug,
        status,
        len(raw_offers),
        items_new,
        items_updated,
        items_deactivated,
        parse_errors,
        monotonic() - started,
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
    region_key = _region_key(slug, settings)

    logger.info("Starting collection for %s at %s", slug, collector.base_url)
    supermarket_id, store_id = ensure_catalog_entry(
        conn,
        slug,
        website=collector.base_url,
        region_key=region_key,
    )
    logger.info(
        "Catalog ready for %s: supermarket_id=%d store_id=%s region=%s",
        slug,
        supermarket_id,
        store_id,
        region_key,
    )

    runs = ScrapeRunRepository(conn)
    run_id = runs.start(supermarket_id, store_id)
    conn.commit()
    logger.info("Created scrape run %d", run_id)

    try:
        raw_offers = await collector.collect()
        logger.info("Collected %d raw offers from %s", len(raw_offers), slug)
        report = ingest_raw_offers(
            conn,
            raw_offers,
            supermarket_slug=slug,
            store_region_key=region_key,
            supermarket_id=supermarket_id,
            store_id=store_id,
            run_id=run_id,
        )
        conn.commit()
        return report
    except Exception as exc:  # noqa: BLE001 - audit any failure before re-raising
        conn.rollback()
        runs.finish(run_id, status="failed", error=str(exc))
        conn.commit()
        logger.exception("Collection run %s for %s failed", run_id, slug)
        raise
