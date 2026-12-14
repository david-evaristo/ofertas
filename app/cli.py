"""Command-line interface for database setup, collection, and status."""

import argparse
import asyncio
import json
import logging
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from app.config import Settings, get_settings
from app.domain.exceptions import OffersError
from app.logging_config import (
    build_collection_log_path,
    cleanup_expired_logs,
    log_context,
    setup_logging,
)
from app.persistence.database import get_connection, init_db
from app.persistence.repositories import ScrapeRunRepository
from app.services.catalog_migration import (
    backfill_products_from_reference,
    import_reference_catalog,
)
from app.services.catalog_stats import catalog_counts
from app.services.enrichment import enrich_active_products, revalidate_enriched_products
from app.services.ingestion import run_collection
from app.services.jauserve_catalog_sync import sync_jauserve_catalog
from app.services.pdf_image_backfill import backfill_pdf_images
from app.services.savegnago_catalog_sync import sync_savegnago_catalog
from app.services.standardization import standardize_active_products

logger = logging.getLogger(__name__)


def _init_db(args: argparse.Namespace, settings: Settings) -> int:
    """Create the SQLite schema at the configured database path."""
    with get_connection(settings.database_path) as conn:
        init_db(conn)
    print(f"Initialized database at {settings.database_path}")
    return 0


def _collect(
    args: argparse.Namespace,
    settings: Settings,
    *,
    log_file: Path | None = None,
) -> int:
    """Run a collector and persist the offers it returns."""
    emit_json = bool(getattr(args, "json", False))
    with log_context(slug=args.slug):
        if settings.log_to_file:
            removed_logs = cleanup_expired_logs(
                settings.log_dir,
                settings.log_retention_days,
            )
            if removed_logs:
                logger.info("Removed %d expired collection log file(s)", removed_logs)
        logger.info(
            "Collection command started for %s (database: %s%s)",
            args.slug,
            settings.database_path,
            f", log: {log_file}" if log_file is not None else "",
        )
        with get_connection(settings.database_path) as conn:
            init_db(conn)
            report = asyncio.run(run_collection(conn, args.slug, settings=settings))

        logger.info(
            "Collection command finished for %s: status=%s found=%d new=%d "
            "updated=%d deactivated=%d invalid=%d needs_review=%d club=%d "
            "elapsed=%.2fs run=%d",
            report.supermarket_slug,
            report.status,
            report.items_found,
            report.items_new,
            report.items_updated,
            report.items_deactivated,
            report.parse_errors,
            report.needs_review_count,
            report.club_offers_count,
            report.elapsed_seconds,
            report.run_id,
        )
    telemetry = report.telemetry
    if emit_json:
        payload: dict[str, object] = {
            "slug": report.supermarket_slug,
            "status": report.status,
            "items_found": report.items_found,
            "items_new": report.items_new,
            "items_updated": report.items_updated,
            "items_deactivated": report.items_deactivated,
            "parse_errors": report.parse_errors,
            "needs_review_count": report.needs_review_count,
            "club_offers_count": report.club_offers_count,
            "elapsed_seconds": round(report.elapsed_seconds, 2),
            "collect_seconds": round(report.collect_seconds, 2),
            "persist_seconds": round(report.persist_seconds, 2),
            "run_id": report.run_id,
            "log_file": str(log_file) if log_file is not None else None,
        }
        if telemetry is not None:
            payload["campaigns"] = [asdict(c) for c in telemetry.campaigns]
            payload["enrichment"] = {
                "matched_offers": telemetry.enriched_offers,
                "ean_added": telemetry.enriched_ean,
                "image_url_added": telemetry.enriched_image_url,
                "physical_ean_coverage": telemetry.physical_ean_coverage,
                "physical_image_coverage": telemetry.physical_image_coverage,
                "physical_brand_coverage": telemetry.physical_brand_coverage,
                "image_source_online": telemetry.image_source_online,
                "image_source_crop": telemetry.image_source_crop,
                "bbox_present": telemetry.bbox_present,
                "bbox_rejected": telemetry.bbox_rejected,
                "image_crop_added": telemetry.image_crop_added,
                "image_crop_skipped": telemetry.image_crop_skipped,
                "image_crop_rejected": telemetry.image_crop_rejected,
            }
        print(json.dumps(payload, default=str))
    else:
        print(
            f"Collected {report.items_found} offers from {report.supermarket_slug}: "
            f"{report.items_new} new, {report.items_updated} updated, "
            f"{report.items_deactivated} deactivated, {report.parse_errors} invalid, "
            f"{report.needs_review_count} needs_review, {report.club_offers_count} club "
            f"(status: {report.status}, run: {report.run_id}, "
            f"elapsed: {report.elapsed_seconds:.2f}s)"
        )
        if telemetry is not None and telemetry.campaigns:
            for camp in telemetry.campaigns:
                print(
                    f"  - campaign={camp.campaign_key}: "
                    f"bands={camp.bands_cached}/{camp.bands_total} cached, "
                    f"llm_calls={camp.bands_llm}, "
                    f"offers={camp.offers_emitted}, "
                    f"needs_review={camp.needs_review_count}, "
                    f"elapsed={camp.elapsed_seconds:.2f}s"
                )
            if telemetry.enriched_offers:
                print(
                    f"  - catalog_enrichment: {telemetry.enriched_offers} matched "
                    f"(ean={telemetry.enriched_ean}, image_url={telemetry.enriched_image_url})"
                )
        if log_file is not None:
            print(f"Log file: {log_file}")
    return 0 if report.status == "success" else 1


def _status(args: argparse.Namespace, settings: Settings) -> int:
    """Print catalog totals and the most recent scrape runs."""
    db_path = settings.database_path
    if not db_path.exists():
        print(f"Database not initialized: {db_path}. Run `init-db` first.")
        return 1

    try:
        with get_connection(db_path) as conn:
            counts = catalog_counts(conn)
            runs = ScrapeRunRepository(conn).list_recent(limit=5)
    except sqlite3.OperationalError as exc:
        print(f"Database not initialized: {db_path} ({exc}). Run `init-db` first.")
        return 1

    print(f"Database: {db_path}")
    print(
        "Catalog: "
        f"{counts['supermarkets']} supermarkets, {counts['stores']} stores, "
        f"{counts['categories']} categories, {counts['products']} products, "
        f"{counts['active_offers']} active offers"
    )

    if not runs:
        print("Scrape runs: none")
        return 0

    print("Recent scrape runs:")
    for run in runs:
        finished = run.finished_at or "running"
        print(
            f"  #{run.id} {run.supermarket_slug} {run.status} "
            f"started={run.started_at} finished={finished} "
            f"found={run.items_found} new={run.items_new} "
            f"updated={run.items_updated}"
            + (f" error={run.error}" if run.error else "")
        )
    return 0


def _enrich(args: argparse.Namespace, settings: Settings) -> int:
    """Enrich active products missing EAN or image_url via local DB and Open Food Facts."""
    db_path = settings.database_path
    if not db_path.exists():
        print(f"Database not initialized: {db_path}. Run `init-db` first.")
        return 1

    with get_connection(db_path) as conn:
        init_db(conn)
        report = enrich_active_products(
            conn,
            settings,
            supermarkets=getattr(args, "supermarket", None),
            use_openfoodfacts=not bool(getattr(args, "local_only", False)),
            use_sitemap=bool(getattr(args, "use_sitemap", False)),
            retry_not_found=bool(getattr(args, "retry_not_found", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
        )

    mode = "DRY RUN" if report.dry_run else "PERSISTED"
    print(
        f"Enrichment [{mode}]: checked={report.active_products_checked}, "
        f"eans_local={report.eans_added_local}, eans_off={report.eans_added_remote}, "
        f"images={report.images_added}, not_found={report.not_found}, "
        f"ambiguous={report.ambiguous}, skipped_no_brand={report.skipped_no_brand}"
    )
    return 0


def _standardize(args: argparse.Namespace, settings: Settings) -> int:
    """Standardize active products into canonical names, brands, categories, and measures."""
    db_path = settings.database_path
    if not db_path.exists():
        print(f"Database not initialized: {db_path}. Run `init-db` first.")
        return 1

    with get_connection(db_path) as conn:
        init_db(conn)
        report = standardize_active_products(
            conn,
            settings,
            supermarkets=getattr(args, "supermarket", None),
            use_llm=not bool(getattr(args, "no_llm", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
        )

    mode = "DRY RUN" if report.dry_run else "PERSISTED"
    print(
        f"Standardization [{mode}]: products={report.products_total}, "
        f"cache_hits={report.cache_hits}, llm={report.llm_normalized}, "
        f"deterministic={report.deterministic_normalized}"
    )
    return 0


def _import_reference(args: argparse.Namespace, settings: Settings) -> int:
    """Import external catalog metadata into `catalog_reference` and backfill products."""
    db_path = settings.database_path
    source_db = Path(args.source_db)
    dry_run = bool(getattr(args, "dry_run", False))
    skip_backfill = bool(getattr(args, "skip_backfill", False))
    allow_rep_img = not bool(getattr(args, "no_representative_image", False))

    with get_connection(db_path) as conn:
        init_db(conn)
        import_report = import_reference_catalog(
            conn,
            source_db,
            dry_run=dry_run,
        )
        mode = "DRY RUN" if dry_run else "PERSISTED"
        print(
            f"Import reference [{mode}]: read={import_report.source_rows_read}, "
            f"upserted={import_report.reference_upserted}, "
            f"skipped={import_report.skipped_without_metadata}"
        )
        if not skip_backfill:
            backfill_report = backfill_products_from_reference(
                conn,
                supermarkets=getattr(args, "supermarket", None),
                allow_representative_image=allow_rep_img,
                dry_run=dry_run,
            )
            print(
                f"Backfill [{mode}]: checked={backfill_report.products_checked}, "
                f"eans_added={backfill_report.eans_added}, "
                f"images_added={backfill_report.images_added}, "
                f"exact_ean={backfill_report.matched_exact_ean}, "
                f"strict_ean={backfill_report.matched_strict_ean}, "
                f"rep_image={backfill_report.matched_representative_image}"
            )
    return 0


def _sync_catalog(args: argparse.Namespace, settings: Settings) -> int:
    """Synchronize `catalog_reference` from official site metadata and backfill products."""
    slug = str(args.slug).strip().lower()
    if slug == "jauserve":
        return _sync_jauserve_catalog(args, settings)
    if slug != "savegnago":
        print(
            f"Unsupported catalog sync supermarket: {slug} "
            "(supported: savegnago, jauserve)"
        )
        return 1

    with get_connection(settings.database_path) as conn:
        init_db(conn)
        report = asyncio.run(
            sync_savegnago_catalog(
                conn,
                settings,
                limit=getattr(args, "limit", None),
                refresh_sitemap=bool(getattr(args, "refresh_sitemap", False)),
                dry_run=bool(getattr(args, "dry_run", False)),
            )
        )

    mode = "DRY RUN" if report.dry_run else "PERSISTED"
    print(
        f"Catalog sync [{mode}] ({slug}): sitemap_urls={report.sitemap_urls_loaded}, "
        f"checked={report.products_checked}, matched={report.sitemap_matched}, "
        f"ambiguous={report.sitemap_ambiguous}, not_found={report.sitemap_not_found}, "
        f"already_known={report.already_in_reference}, fetched={report.pdp_fetched}, "
        f"failed={report.pdp_failed}, reference_upserted={report.reference_upserted}, "
        f"products_updated={report.products_updated}"
    )
    return 0


def _sync_jauserve_catalog(args: argparse.Namespace, settings: Settings) -> int:
    """Synchronize Jau Serve product metadata from product detail pages."""
    with get_connection(settings.database_path) as conn:
        init_db(conn)
        report = asyncio.run(
            sync_jauserve_catalog(
                conn,
                settings,
                limit=getattr(args, "limit", None),
                dry_run=bool(getattr(args, "dry_run", False)),
            )
        )

    mode = "DRY RUN" if report.dry_run else "PERSISTED"
    print(
        f"Catalog sync [{mode}] (jauserve): checked={report.products_checked}, "
        f"already_known={report.already_in_reference}, queued={report.queued}, "
        f"fetched={report.pdp_fetched}, failed={report.pdp_failed}, "
        f"rejected={report.pdp_rejected}, robots_skipped={report.robots_skipped}, "
        f"reference_upserted={report.reference_upserted}, "
        f"products_updated={report.products_updated}, brand={report.brand_added}, "
        f"ean={report.ean_added}, image={report.image_added}, "
        f"category={report.category_added}"
    )
    return 0


def _backfill_pdf_images(args: argparse.Namespace, settings: Settings) -> int:
    """Extract embedded PDF product images as fallback for products missing `image_url`."""
    db_path = settings.database_path
    if not db_path.exists():
        print(f"Database not initialized: {db_path}. Run `init-db` first.")
        return 1

    with get_connection(db_path) as conn:
        init_db(conn)
        report = backfill_pdf_images(
            conn,
            settings,
            supermarkets=getattr(args, "supermarket", None),
            dry_run=bool(getattr(args, "dry_run", False)),
        )

    mode = "DRY RUN" if report.dry_run else "PERSISTED"
    print(
        f"PDF image backfill [{mode}]: checked={report.products_checked}, "
        f"pdfs={report.pdfs_opened}, extracted={report.images_extracted}, "
        f"updated={report.products_updated}, no_match={report.skipped_no_match}, "
        f"no_pdf={report.skipped_no_pdf}"
    )
    return 0


def _revalidate_enrichment(args: argparse.Namespace, settings: Settings) -> int:
    """Audit active matched products and reset invalid EAN assignments."""
    db_path = settings.database_path
    if not db_path.exists():
        print(f"Database not initialized: {db_path}. Run `init-db` first.")
        return 1

    with get_connection(db_path) as conn:
        init_db(conn)
        report = revalidate_enriched_products(
            conn,
            supermarkets=getattr(args, "supermarket", None),
            dry_run=bool(getattr(args, "dry_run", False)),
        )

    for finding in report.findings:
        print(
            f"  [id={finding.product_id}] ({finding.supermarket_slug}) "
            f"{finding.product_name} | ean={finding.ean} | "
            f"ref={finding.reference_name or '-'} | reason={finding.reason} | "
            f"clear_image={finding.clear_image}"
        )

    mode = "DRY RUN" if report.dry_run else "PERSISTED"
    print(
        f"Enrichment revalidation [{mode}]: checked={report.products_checked}, "
        f"rejected={report.products_rejected}, images_cleared={report.images_cleared}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser with every supported command."""
    parser = argparse.ArgumentParser(
        prog="app.cli",
        description="Collect supermarket offers and inspect the local catalog.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init-db", help="Create the SQLite schema.")
    init_parser.set_defaults(handler=_init_db)

    collect_parser = subparsers.add_parser(
        "collect", help="Run a collector and persist its offers."
    )
    collect_parser.add_argument("slug", help="Registered supermarket slug, e.g. savegnago.")
    collect_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit one JSON summary line on stdout and logs on stderr.",
    )
    collect_parser.set_defaults(handler=_collect)

    status_parser = subparsers.add_parser(
        "status", help="Show catalog totals and recent scrape runs."
    )
    status_parser.set_defaults(handler=_status)

    enrich_parser = subparsers.add_parser(
        "enrich", help="Enrich active products missing EAN or image URL."
    )
    enrich_parser.add_argument(
        "--supermarket",
        action="append",
        default=None,
        help="Restrict enrichment to specific supermarket slug(s).",
    )
    enrich_parser.add_argument(
        "--local-only",
        action="store_true",
        help="Only cross-reference the local database without calling Open Food Facts.",
    )
    enrich_parser.add_argument(
        "--use-sitemap",
        action="store_true",
        help="Sync Savegnago sitemaps/PDPs into catalog_reference before enrichment.",
    )
    enrich_parser.add_argument(
        "--retry-not-found",
        action="store_true",
        help="Re-attempt enrichment for products previously marked not_found/ambiguous.",
    )
    enrich_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview enrichment counts without writing to the database.",
    )
    enrich_parser.set_defaults(handler=_enrich)

    standardize_parser = subparsers.add_parser(
        "standardize", help="Standardize active products for dynamic comparison."
    )
    standardize_parser.add_argument(
        "--supermarket",
        action="append",
        default=None,
        help="Restrict standardization to specific supermarket slug(s).",
    )
    standardize_parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Use deterministic standardization without calling Gemini.",
    )
    standardize_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview standardization counts without writing to the database.",
    )
    standardize_parser.set_defaults(handler=_standardize)

    import_ref_parser = subparsers.add_parser(
        "import-reference",
        help="Import EAN and image metadata from an external SQLite database.",
    )
    import_ref_parser.add_argument(
        "source_db",
        help="Path to the source SQLite database (e.g. data/offers-extracao-site.db).",
    )
    import_ref_parser.add_argument(
        "--supermarket",
        action="append",
        default=None,
        help="Restrict backfill to specific supermarket slug(s).",
    )
    import_ref_parser.add_argument(
        "--skip-backfill",
        action="store_true",
        help="Only import into catalog_reference without updating products.",
    )
    import_ref_parser.add_argument(
        "--no-representative-image",
        action="store_true",
        help="Disable representative image fallback for multi-flavor branded items.",
    )
    import_ref_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview import and backfill counts without writing to the database.",
    )
    import_ref_parser.set_defaults(handler=_import_reference)

    sync_catalog_parser = subparsers.add_parser(
        "sync-catalog",
        help="Sync product metadata from official site catalog into catalog_reference.",
    )
    sync_catalog_parser.add_argument(
        "slug",
        help="Supermarket slug to synchronize (savegnago, jauserve).",
    )
    sync_catalog_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of PDP pages to fetch in this run.",
    )
    sync_catalog_parser.add_argument(
        "--refresh-sitemap",
        action="store_true",
        help="Ignore cached sitemap URLs and fetch them again (Savegnago only).",
    )
    sync_catalog_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Match against sitemaps without fetching PDPs or writing to the database.",
    )
    sync_catalog_parser.set_defaults(handler=_sync_catalog)

    pdf_img_parser = subparsers.add_parser(
        "backfill-pdf-images",
        help="Extract embedded PDF product images as fallback for missing image_url.",
    )
    pdf_img_parser.add_argument(
        "--supermarket",
        action="append",
        default=None,
        help="Restrict backfill to specific supermarket slug(s).",
    )
    pdf_img_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview matches without writing PNGs or updating the database.",
    )
    pdf_img_parser.set_defaults(handler=_backfill_pdf_images)

    revalidate_parser = subparsers.add_parser(
        "revalidate-enrichment",
        help="Revalidate matched products against catalog_reference and reset invalid EANs.",
    )
    revalidate_parser.add_argument(
        "--supermarket",
        action="append",
        default=None,
        help="Restrict revalidation to specific supermarket slug(s).",
    )
    revalidate_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report invalid matches without modifying the database.",
    )
    revalidate_parser.set_defaults(handler=_revalidate_enrichment)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, configure logging, and dispatch the command."""
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    log_stream = sys.stderr if getattr(args, "json", False) else None
    log_file: Path | None = None
    if args.command == "collect" and settings.log_to_file:
        log_file = build_collection_log_path(settings.log_dir, args.slug)
    setup_logging(settings.log_level, stream=log_stream, log_file=log_file)

    try:
        if args.command == "collect":
            return int(_collect(args, settings, log_file=log_file))
        return int(args.handler(args, settings))
    except OffersError as exc:
        logger.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        logger.warning("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
