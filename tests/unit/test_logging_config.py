"""Unit tests for logging correlation context, file persistence, and retention."""

import io
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

from app.logging_config import (
    build_collection_log_path,
    cleanup_expired_logs,
    log_context,
    setup_logging,
)


def test_setup_logging_writes_context_to_stream_and_file(tmp_path: Path) -> None:
    """Include `[slug run=#id]` in both stream and file outputs."""
    stream = io.StringIO()
    log_file = tmp_path / "logs" / "collect_savegnago_20261213_021500.log"
    setup_logging("INFO", stream=stream, log_file=log_file)

    logger = logging.getLogger("tests.logging")
    with log_context(slug="savegnago-physical", run_id=42):
        logger.info("Band 1/4 done")

    for handler in logging.getLogger().handlers:
        handler.flush()

    stream_text = stream.getvalue()
    file_text = log_file.read_text(encoding="utf-8")
    assert "[savegnago-physical run=#42] Band 1/4 done" in stream_text
    assert "tests.logging |" not in stream_text
    assert "[savegnago-physical run=#42] tests.logging | Band 1/4 done" in file_text


def test_build_collection_log_path_sanitizes_slug(tmp_path: Path) -> None:
    """Format timestamped collection log paths safely."""
    fixed_now = datetime(2026, 12, 13, 2, 15, 30)
    path = build_collection_log_path(tmp_path, "supertonin-physical", now=fixed_now)
    assert path == tmp_path / "collect_supertonin-physical_20261213_021530.log"


def test_cleanup_expired_logs_preserves_non_collection_logs(tmp_path: Path) -> None:
    """Delete only expired `collect_*.log` files while preserving other logs."""
    now = datetime(2026, 12, 13, 12, 0, 0)
    old_ts = (now - timedelta(days=40)).timestamp()
    recent_ts = (now - timedelta(days=2)).timestamp()

    expired_collect = tmp_path / "collect_savegnago_20261001_010000.log"
    recent_collect = tmp_path / "collect_savegnago_20261211_010000.log"
    api_log = tmp_path / "api.log"

    for file_path in (expired_collect, recent_collect, api_log):
        file_path.write_text("log line\n", encoding="utf-8")

    os.utime(expired_collect, (old_ts, old_ts))
    os.utime(api_log, (old_ts, old_ts))
    os.utime(recent_collect, (recent_ts, recent_ts))

    removed = cleanup_expired_logs(tmp_path, retention_days=30, now=now)

    assert removed == 1
    assert not expired_collect.exists()
    assert recent_collect.exists()
    assert api_log.exists()
