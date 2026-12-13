"""Logging configuration, execution correlation context, and file persistence."""

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from pathlib import Path
from typing import TextIO

_log_context: ContextVar[str] = ContextVar("log_context", default="")


def format_log_context(*, slug: str | None = None, run_id: int | None = None) -> str:
    """Format the correlation prefix injected into every log line."""
    parts: list[str] = []
    if slug:
        parts.append(slug)
    if run_id is not None:
        parts.append(f"run=#{run_id}")
    if not parts:
        return ""
    return f"[{' '.join(parts)}] "


@contextmanager
def log_context(*, slug: str | None = None, run_id: int | None = None) -> Iterator[None]:
    """Bind correlation metadata (`slug`, `run_id`) to the current async/thread context."""
    token = _log_context.set(format_log_context(slug=slug, run_id=run_id))
    try:
        yield
    finally:
        _log_context.reset(token)


class _ContextFilter(logging.Filter):
    """Inject the active `run_context` string into every `LogRecord`."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Attach `run_context` to `record` and allow it through."""
        record.run_context = _log_context.get()
        return True


def build_collection_log_path(
    log_dir: Path,
    slug: str,
    *,
    now: datetime | None = None,
) -> Path:
    """Return a timestamped log file path for a collection command."""
    timestamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    safe_slug = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in slug)
    return log_dir / f"collect_{safe_slug}_{timestamp}.log"


def cleanup_expired_logs(
    log_dir: Path,
    retention_days: int,
    *,
    now: datetime | None = None,
) -> int:
    """Delete expired `collect_*.log` files older than `retention_days`."""
    if not log_dir.exists():
        return 0
    cutoff = (now or datetime.now()) - timedelta(days=retention_days)
    cutoff_ts = cutoff.timestamp()
    removed = 0
    for path in log_dir.glob("collect_*.log"):
        if path.is_file() and path.stat().st_mtime < cutoff_ts:
            path.unlink()
            removed += 1
    return removed


_NOISY_THIRD_PARTY_LOGGERS = (
    "httpx",
    "httpx2",
    "httpcore",
    "google_genai",
    "google.genai",
)


def setup_logging(
    level: str = "INFO",
    *,
    stream: TextIO | None = None,
    log_file: Path | None = None,
) -> None:
    """Configure root logging with compact console output and detailed file output."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    context_filter = _ContextFilter()

    console_formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-5s | %(run_context)s%(message)s",
        datefmt="%H:%M:%S",
    )
    file_formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(run_context)s%(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    handlers: list[logging.Handler] = []
    stream_handler = logging.StreamHandler(stream or sys.stdout)
    stream_handler.setFormatter(console_formatter)
    stream_handler.addFilter(context_filter)
    handlers.append(stream_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(file_formatter)
        file_handler.addFilter(context_filter)
        handlers.append(file_handler)

    logging.basicConfig(
        level=numeric_level,
        handlers=handlers,
        force=True,
    )

    if numeric_level > logging.DEBUG:
        for noisy_name in _NOISY_THIRD_PARTY_LOGGERS:
            logging.getLogger(noisy_name).setLevel(logging.WARNING)
