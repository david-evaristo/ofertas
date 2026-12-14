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
from app.domain.schemas import OfferChannel, RawOffer
from app.logging_config import log_context
from app.persistence.repositories import (
    ProductRepository,
    ScrapeExtractionRepository,
    ScrapeRunRepository,
    ScrapeRunStatus,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.flyer_extractor import CollectionTelemetry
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
    elapsed_seconds: float = 0.0
    collect_seconds: float = 0.0
    persist_seconds: float = 0.0
    needs_review_count: int = 0
    club_offers_count: int = 0
    telemetry: CollectionTelemetry | None = None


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
    if slug in {"jauserve-physical", "savegnago-physical", "supertonin-physical"}:
        return [None]
    if slug == "supertonin":
        cd_ids = settings.supertonin_cd_ids
        return [f"cd-{cd_id}" for cd_id in cd_ids] if cd_ids else [None]
    return [None]


def _ensure_physical_stores(
    conn: sqlite3.Connection,
    supermarket_id: int,
    supermarket_slug: str,
    settings: Settings,
    *,
    city: str = DEFAULT_CITY,
) -> dict[str, int]:
    """Ensure the physical Sao Carlos stores exist for a physical flyer collector."""
    if supermarket_slug == "jauserve":
        store_numbers = settings.jauserve_store_numbers
    elif supermarket_slug == "savegnago":
        store_numbers = settings.savegnago_store_numbers
    elif supermarket_slug == "supertonin":
        store_numbers = settings.supertonin_store_numbers
    else:
        return {}
    name = _display_name(supermarket_slug)
    stores = StoreRepository(conn)
    mapping: dict[str, int] = {}
    for number in store_numbers:
        region_key = f"store-{number}"
        store_id = stores.upsert(
            supermarket_id=supermarket_id,
            region_key=region_key,
            name=f"{name} {city} ({region_key})",
            city=city,
        )
        mapping[region_key] = store_id
    return mapping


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
    *,
    elapsed_seconds: float = 0.0,
    collect_seconds: float = 0.0,
    persist_seconds: float = 0.0,
    telemetry: CollectionTelemetry | None = None,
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
        elapsed_seconds=elapsed_seconds,
        collect_seconds=collect_seconds,
        persist_seconds=persist_seconds,
        needs_review_count=sum(report.needs_review_count for report in reports),
        club_offers_count=sum(report.club_offers_count for report in reports),
        telemetry=telemetry,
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
    default_channel: OfferChannel = "online",
    store_id_by_region: dict[str, int] | None = None,
) -> IngestionReport:
    """Normalize and persist raw offers, then close the scrape run.

    Offers that cannot be normalized are skipped and counted as parse errors.
    When the collection is incomplete, missing offers are not deactivated to
    avoid retiring valid catalog entries; the run is marked `partial`.
    """
    products = ProductRepository(conn)
    runs = ScrapeRunRepository(conn)
    stores_repo = StoreRepository(conn)
    started = monotonic()

    logger.info(
        "Persisting %d raw offers into the catalog (region=%s)",
        len(raw_offers),
        store_region_key,
    )
    seen_by_scope: dict[tuple[OfferChannel, str | None], list[int]] = {}
    category_cache: dict[str, int] = {}
    product_cache: dict[tuple[str, str], int] = {}
    region_cache: dict[str, int] = dict(store_id_by_region or {})
    items_new = 0
    items_updated = 0
    parse_errors = 0
    needs_review_count = 0
    club_offers_count = 0
    normalize_seconds = 0.0
    persist_seconds = 0.0
    progress_step = 100 if len(raw_offers) > 250 else 50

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

        resolved_store_ids: list[int] | None = None
        if offer.store_region_keys:
            resolved_store_ids = []
            for key in offer.store_region_keys:
                cached_store_id = region_cache.get(key)
                if cached_store_id is None:
                    found = stores_repo.get_by_region_key(supermarket_id, key)
                    if found is not None:
                        cached_store_id = found.id
                        region_cache[key] = cached_store_id
                if cached_store_id is not None and cached_store_id not in resolved_store_ids:
                    resolved_store_ids.append(cached_store_id)

        db_started = monotonic()
        result = products.upsert_offer(
            offer,
            supermarket_id=supermarket_id,
            store_id=store_id,
            store_id_resolved=True,
            store_ids=resolved_store_ids,
            category_cache=category_cache,
            product_cache=product_cache,
        )
        persist_seconds += monotonic() - db_started
        scope_key = (offer.channel, offer.campaign_key)
        seen_by_scope.setdefault(scope_key, []).append(result.product_id)
        if offer.needs_review:
            needs_review_count += 1
        if offer.club_price is not None:
            club_offers_count += 1
        if result.product_created:
            items_new += 1
            logger.debug("Inserted new product %r (id=%d)", offer.name, result.product_id)
        else:
            items_updated += 1
            logger.debug("Updated product %r (id=%d)", offer.name, result.product_id)

        if index % progress_step == 0 or index == len(raw_offers):
            logger.info(
                "Persisted %d/%d raw offers (%d new, %d updated, %d invalid)",
                index,
                len(raw_offers),
                items_new,
                items_updated,
                parse_errors,
            )

    deactivate_started = monotonic()
    items_deactivated = 0
    if complete:
        if seen_by_scope:
            for (channel, campaign_key), product_ids in seen_by_scope.items():
                items_deactivated += products.deactivate_missing_offers(
                    supermarket_id,
                    store_id,
                    product_ids,
                    channel=channel,
                    campaign_key=campaign_key,
                )
        else:
            items_deactivated += products.deactivate_missing_offers(
                supermarket_id,
                store_id,
                [],
                channel=default_channel,
                campaign_key=None,
            )
        if default_channel == "physical" or any(ch == "physical" for ch, _ in seen_by_scope):
            items_deactivated += products.deactivate_expired_offers(
                supermarket_id,
                channel="physical",
            )
    else:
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
        "deactivated=%d invalid=%d needs_review=%d club=%d elapsed=%.2fs normalize=%.2fs "
        "persist=%.2fs deactivate=%.2fs",
        supermarket_slug,
        store_region_key,
        status,
        len(raw_offers),
        items_new,
        items_updated,
        items_deactivated,
        parse_errors,
        needs_review_count,
        club_offers_count,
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
        elapsed_seconds=elapsed,
        persist_seconds=persist_seconds,
        needs_review_count=needs_review_count,
        club_offers_count=club_offers_count,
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
    catalog_slug = collector.supermarket_slug
    region_keys = _region_keys(slug, settings)
    is_physical = slug in {"jauserve-physical", "savegnago-physical", "supertonin-physical"}
    default_channel: OfferChannel = "physical" if is_physical else "online"
    total_started = monotonic()

    with log_context(slug=slug):
        logger.info("Starting collection for %s at %s", slug, collector.base_url)
        catalog_started = monotonic()
        supermarket_id, stores = ensure_catalog_entry(
            conn,
            catalog_slug,
            website=collector.catalog_website,
            region_keys=region_keys,
        )
        physical_store_map = (
            _ensure_physical_stores(conn, supermarket_id, catalog_slug, settings)
            if is_physical
            else {}
        )
        logger.info(
            "Catalog ready for %s: supermarket_id=%d regions=%s elapsed=%.2fs",
            catalog_slug,
            supermarket_id,
            [region_key for region_key, _ in stores],
            monotonic() - catalog_started,
        )

        runs = ScrapeRunRepository(conn)
        run_ids = [runs.start(supermarket_id, store_id) for _, store_id in stores]
        conn.commit()
        with log_context(slug=slug, run_id=run_ids[0]):
            logger.info("Created scrape run(s): %s", run_ids)

            try:
                collector.bind_run_context(conn, supermarket_id, run_ids[0])
                collect_started = monotonic()
                raw_offers = await collector.collect()
                collect_seconds = monotonic() - collect_started
                logger.info(
                    "Collected %d raw offers from %s in %.2fs",
                    len(raw_offers),
                    slug,
                    collect_seconds,
                )

                if collector.extractions:
                    extractions_repo = ScrapeExtractionRepository(conn)
                    for extraction in collector.extractions:
                        if extraction.id is None:
                            extractions_repo.insert(
                                extraction.model_copy(
                                    update={
                                        "scrape_run_id": extraction.scrape_run_id or run_ids[0],
                                        "supermarket_id": (
                                            extraction.supermarket_id or supermarket_id
                                        ),
                                    }
                                )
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
                            supermarket_slug=catalog_slug,
                            store_region_key=region_key,
                            supermarket_id=supermarket_id,
                            store_id=store_id,
                            run_id=run_id,
                            complete=(
                                collector.complete
                                and region_key not in collector.incomplete_regions
                            ),
                            default_channel=default_channel,
                            store_id_by_region=physical_store_map,
                        )
                    )
                persist_seconds = monotonic() - persist_started
                conn.commit()
                total_seconds = monotonic() - total_started
                telemetry = collector.telemetry
                report = _merge_reports(
                    catalog_slug,
                    region_keys[0],
                    reports,
                    elapsed_seconds=total_seconds,
                    collect_seconds=collect_seconds,
                    persist_seconds=persist_seconds,
                    telemetry=telemetry,
                )
                extra_flyer_info = ""
                if telemetry is not None:
                    total_llm = sum(c.bands_llm for c in telemetry.campaigns)
                    total_cached = sum(c.bands_cached for c in telemetry.campaigns)
                    extra_flyer_info = (
                        f" campaigns={len(telemetry.campaigns)}"
                        f" bands_cached={total_cached} llm_calls={total_llm}"
                    )
                logger.info(
                    "Collection pipeline finished for %s: status=%s found=%d new=%d updated=%d "
                    "deactivated=%d invalid=%d needs_review=%d club=%d total=%.2fs "
                    "collect=%.2fs group=%.2fs persist=%.2fs%s",
                    slug,
                    report.status,
                    report.items_found,
                    report.items_new,
                    report.items_updated,
                    report.items_deactivated,
                    report.parse_errors,
                    report.needs_review_count,
                    report.club_offers_count,
                    total_seconds,
                    collect_seconds,
                    monotonic() - group_started,
                    persist_seconds,
                    extra_flyer_info,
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
