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
from app.services.catalog_stats import catalog_counts
from app.services.ingestion import run_collection
from app.services.matching import ALL_MATCH_LEVELS, MatchLevel, rebuild_comparisons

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


def _parse_match_levels(raw: str | None) -> tuple[MatchLevel, ...] | None:
    """Parse comma-separated match levels, returning None for all levels."""
    if not raw or not raw.strip():
        return None
    valid = set(ALL_MATCH_LEVELS)
    parsed: list[MatchLevel] = []
    for part in raw.split(","):
        token = part.strip().lower()
        if not token:
            continue
        if token not in valid:
            raise OffersError(
                f"Invalid match level {token!r}; expected one of: {', '.join(ALL_MATCH_LEVELS)}"
            )
        if token not in parsed:
            parsed.append(token)  # type: ignore[arg-type]
    return tuple(parsed) or None


def _match(args: argparse.Namespace, settings: Settings) -> int:
    """Normalize active products and rebuild cross-supermarket comparison groups."""
    db_path = settings.database_path
    if not db_path.exists():
        print(f"Database not initialized: {db_path}. Run `init-db` first.")
        return 1

    only_ean = bool(getattr(args, "only_ean", False))
    skip_ean = bool(getattr(args, "skip_ean", False))
    levels = _parse_match_levels(getattr(args, "levels", None))
    supermarkets = getattr(args, "supermarket", None)

    with get_connection(db_path) as conn:
        init_db(conn)
        report = rebuild_comparisons(
            conn,
            settings,
            use_llm=not bool(getattr(args, "no_llm", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
            enrich_ean=not skip_ean,
            normalize=not only_ean,
            build_groups=not only_ean,
            levels=levels,
            supermarkets=supermarkets,
        )

    mode = "DRY RUN" if report.dry_run else "PERSISTED"
    print(
        f"Comparison match [{mode}]: products={report.products_total}, "
        f"eans_backfilled={report.eans_backfilled}, cache_hits={report.cache_hits}, "
        f"llm={report.llm_normalized}, deterministic={report.deterministic_normalized}"
    )
    print(
        f"Groups: exact={report.exact_groups}, same_brand={report.same_brand_groups}, "
        f"equivalent={report.equivalent_groups}"
    )
    limit = int(getattr(args, "limit", 25) or 25)
    for group in report.previews[:limit]:
        members = " | ".join(group.member_names)
        print(
            f"  [{group.match_level}:{group.match_source}] {group.display_name} "
            f"(unit={group.base_unit or '-'}, score={group.match_score:.2f}) -> {members}"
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

    match_parser = subparsers.add_parser(
        "match", help="Normalize active products and build comparison groups."
    )
    match_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview groups without writing to the database.",
    )
    match_parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Use deterministic normalization without calling Gemini.",
    )
    match_parser.add_argument(
        "--skip-ean",
        action="store_true",
        help="Skip cross-supermarket EAN backfill.",
    )
    match_parser.add_argument(
        "--only-ean",
        action="store_true",
        help="Only backfill missing EANs without normalizing or rebuilding groups.",
    )
    match_parser.add_argument(
        "--levels",
        default=None,
        help="Comma-separated levels to build: exact,same_brand,equivalent.",
    )
    match_parser.add_argument(
        "--supermarket",
        action="append",
        default=None,
        help="Restrict enrichment and comparison to specific supermarket slug(s).",
    )
    match_parser.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Maximum number of group previews to print.",
    )
    match_parser.set_defaults(handler=_match)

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
