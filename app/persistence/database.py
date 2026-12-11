import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Abre uma conexão SQLite configurada com foreign keys e Row factory."""
    target = str(db_path)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Aplica o schema DDL no banco conectado."""
    ddl = SCHEMA_FILE.read_text(encoding="utf-8")
    conn.executescript(ddl)
    conn.commit()


@contextmanager
def get_connection(db_path: Path | str) -> Generator[sqlite3.Connection]:
    """Context manager que garante commit/rollback e fechamento da conexão."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
