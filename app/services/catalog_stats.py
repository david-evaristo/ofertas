"""Read-only catalog totals shared by the CLI and the terminal interface."""

import sqlite3


def catalog_counts(conn: sqlite3.Connection) -> dict[str, int]:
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
