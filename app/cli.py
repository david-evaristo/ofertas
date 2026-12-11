"""Command-line interface for database setup, collection, and status."""

import argparse
import asyncio
import logging
import sqlite3
from collections.abc import Sequence

from app.config import Settings, get_settings
from app.domain.exceptions import OffersError
from app.logging_config import setup_logging
from app.persistence.database import get_connection, init_db
from app.persistence.repositories import ScrapeRunRepository
from app.services.ingestion import run_collection

logger = logging.getLogger(__name__)


def _init_db(args: argparse.Namespace, settings: Settings) -> int:
    """Create the SQLite schema at the configured database path."""
    with get_connection(settings.database_path) as conn:
        init_db(conn)
    print(f"Initialized database at {settings.database_path}")
    return 0


def _collect(args: argparse.Namespace, settings: Settings) -> int:
    """Run a collector and persist the offers it returns."""
    logger.info(
        "Collection command started for %s (database: %s)",
        args.slug,
        settings.database_path,
    )
    with get_connection(settings.database_path) as conn:
        init_db(conn)
        report = asyncio.run(run_collection(conn, args.slug, settings=settings))

    logger.info(
        "Collection command finished for %s: status=%s found=%d new=%d "
        "updated=%d deactivated=%d invalid=%d run=%d",
        report.supermarket_slug,
        report.status,
        report.items_found,
        report.items_new,
        report.items_updated,
        report.items_deactivated,
        report.parse_errors,
        report.run_id,
    )
    print(
        f"Collected {report.items_found} offers from {report.supermarket_slug}: "
        f"{report.items_new} new, {report.items_updated} updated, "
        f"{report.items_deactivated} deactivated, {report.parse_errors} invalid "
        f"(status: {report.status}, run: {report.run_id})"
    )
    return 0 if report.status == "success" else 1


def _status(args: argparse.Namespace, settings: Settings) -> int:
    """Print catalog totals and the most recent scrape runs."""
    db_path = settings.database_path
    if not db_path.exists():
        print(f"Database not initialized: {db_path}. Run `init-db` first.")
        return 1

    try:
        with get_connection(db_path) as conn:
            counts = _catalog_counts(conn)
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


def _catalog_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return row counts for the main catalog tables."""
    active_offers = conn.execute(
        "SELECT COUNT(*) AS total FROM offers WHERE is_active = 1"
    ).fetchone()["total"]
    return {
        "supermarkets": _table_count(conn, "supermarkets"),
        "stores": _table_count(conn, "stores"),
        "categories": _table_count(conn, "categories"),
        "products": _table_count(conn, "products"),
        "active_offers": int(active_offers),
    }


def _table_count(conn: sqlite3.Connection, table: str) -> int:
    """Return the number of rows in a trusted catalog table."""
    row = conn.execute(f"SELECT COUNT(*) AS total FROM {table}").fetchone()
    return int(row["total"])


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
    collect_parser.set_defaults(handler=_collect)

    status_parser = subparsers.add_parser(
        "status", help="Show catalog totals and recent scrape runs."
    )
    status_parser.set_defaults(handler=_status)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, configure logging, and dispatch the command."""
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    setup_logging(settings.log_level)

    try:
        return int(args.handler(args, settings))
    except OffersError as exc:
        logger.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        logger.warning("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
