"""SQLite connection helpers and schema initialization."""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys and a row factory enabled."""
    target = str(db_path)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL;")
    return conn


_PRODUCT_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("base_unit", "TEXT"),
    ("base_quantity", "REAL"),
    ("enrichment_status", "TEXT NOT NULL DEFAULT 'pending'"),
    ("enriched_at", "TEXT"),
)

_OFFER_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("channel", "TEXT NOT NULL DEFAULT 'online'"),
    ("campaign_key", "TEXT"),
    ("store_scope", "TEXT NOT NULL DEFAULT 'specific'"),
    ("club_price", "REAL"),
    ("club_type", "TEXT"),
    ("requires_membership", "INTEGER NOT NULL DEFAULT 0"),
    ("min_quantity", "INTEGER NOT NULL DEFAULT 1"),
    ("combo_unit_price", "REAL"),
    ("limit_per_customer", "TEXT"),
    ("confidence", "REAL"),
    ("needs_review", "INTEGER NOT NULL DEFAULT 0"),
    ("review_reason", "TEXT"),
)

_PRICE_HISTORY_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("channel", "TEXT NOT NULL DEFAULT 'online'"),
    ("club_price", "REAL"),
    ("requires_membership", "INTEGER NOT NULL DEFAULT 0"),
)

_CATALOG_REFERENCE_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("product_url", "TEXT"),
    ("category_path", "TEXT"),
    ("updated_at", "TEXT"),
)


def _migrate_table_columns(
    conn: sqlite3.Connection,
    table_name: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    """Add new columns to pre-existing tables before applying indexes."""
    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    if table_exists is None:
        return

    existing_columns = {
        str(row["name"])
        for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    for column_name, column_def in columns:
        if column_name not in existing_columns:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_def}")


def init_db(conn: sqlite3.Connection) -> None:
    """Apply the DDL schema to the connected database."""
    _migrate_table_columns(conn, "products", _PRODUCT_MIGRATION_COLUMNS)
    _migrate_table_columns(conn, "offers", _OFFER_MIGRATION_COLUMNS)
    _migrate_table_columns(conn, "price_history", _PRICE_HISTORY_MIGRATION_COLUMNS)
    _migrate_table_columns(
        conn, "catalog_reference", _CATALOG_REFERENCE_MIGRATION_COLUMNS
    )
    ddl = SCHEMA_FILE.read_text(encoding="utf-8")
    conn.executescript(ddl)
    conn.commit()


@contextmanager
def get_connection(db_path: Path | str) -> Generator[sqlite3.Connection]:
    """Commit or roll back on exit and always close the connection."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
