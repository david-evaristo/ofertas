"""Unit tests for terminal-interface formatting helpers."""

from datetime import UTC, datetime
from pathlib import Path

from app.persistence.repositories import ScrapeRunRecord
from app.services.supermarket_overview import SupermarketOverview
from app.tui.formatting import (
    format_relative_time,
    format_result,
    parse_json_result,
    parse_log_line,
    summary_markup,
)


def test_parse_log_line_formats_info_level() -> None:
    """Render an INFO line with its color, logger, and message."""
    markup = parse_log_line(
        "2026-12-12 14:32:01 | INFO     | app.services.ingestion | Persisted 10/312"
    )

    assert "#7BFCFF" in markup
    assert "app.services.ingestion" in markup
    assert "Persisted 10/312" in markup


def test_parse_log_line_escapes_markup_characters() -> None:
    """Escape square brackets that appear in product names or messages."""
    markup = parse_log_line(
        "2026-12-12 14:32:01 | WARNING  | app.services.ingestion | Skipping [promo]"
    )

    assert "#F2C46B" in markup
    assert "\\[promo]" in markup


def test_parse_log_line_preserves_unstructured_lines() -> None:
    """Return plain text for lines that do not follow the logging format."""
    assert parse_log_line("plain [text]") == "plain \\[text]"


def test_parse_json_result_accepts_one_object() -> None:
    """Parse the final JSON summary line emitted by `collect --json`."""
    payload = parse_json_result('{"slug": "savegnago", "status": "success"}')

    assert payload == {"slug": "savegnago", "status": "success"}


def test_parse_json_result_rejects_non_json_lines() -> None:
    """Ignore ordinary log lines and malformed JSON."""
    assert parse_json_result("2026-12-12 | INFO | app | message") is None
    assert parse_json_result("{not json}") is None


def test_format_result_summarizes_a_run() -> None:
    """Render the JSON summary as a readable status line."""
    markup = format_result(
        {
            "status": "partial",
            "items_found": 312,
            "items_new": 5,
            "items_updated": 307,
            "items_deactivated": 1,
            "parse_errors": 3,
            "run_id": 42,
        }
    )

    assert "parcial" in markup
    assert "found 312" in markup
    assert "new 5" in markup
    assert "run 42" in markup


def test_format_relative_time_uses_compact_units() -> None:
    """Describe durations in seconds, minutes, hours, and days."""
    now = datetime(2026, 12, 12, 14, 0, 0, tzinfo=UTC)

    assert format_relative_time("2026-12-12T13:59:30Z", now=now) == "há 30s"
    assert format_relative_time("2026-12-12T13:30:00Z", now=now) == "há 30min"
    assert format_relative_time("2026-12-12T12:00:00Z", now=now) == "há 2h"
    assert format_relative_time("2026-12-10T14:00:00Z", now=now) == "há 2d"


def test_format_relative_time_handles_missing_and_future_values() -> None:
    """Return a dash for missing/invalid values and `agora` for the future."""
    now = datetime(2026, 12, 12, 14, 0, 0, tzinfo=UTC)

    assert format_relative_time(None, now=now) == "—"
    assert format_relative_time("not-a-date", now=now) == "—"
    assert format_relative_time("2026-12-12T15:00:00Z", now=now) == "agora"


def _running_overview() -> SupermarketOverview:
    """Build an overview whose latest run is still marked as running."""
    return SupermarketOverview(
        slug="jauserve",
        name="Jau Serve",
        stores=1,
        categories=1,
        products=10,
        active_offers=10,
        last_run=ScrapeRunRecord(
            id=1,
            supermarket_slug="jauserve",
            store_id=None,
            started_at="2026-12-12T10:00:00Z",
            finished_at=None,
            status="running",
            items_found=0,
            items_new=0,
            items_updated=0,
            error=None,
        ),
    )


def test_summary_marks_stale_running_run_as_interrupted() -> None:
    """Distinguish a genuinely active run from a stale `running` row."""
    overview = _running_overview()
    path = Path("data/offers.db")

    stale = summary_markup(overview, path)
    active = summary_markup(overview, path, active=True)

    assert "interrompida" in stale
    assert "rodando" not in stale
    assert "rodando" in active
    assert "interrompida" not in active


def test_summary_renders_coverage_and_sitemap_cache_age() -> None:
    """Summary markup should include EAN, image, standardization, and cache age."""
    overview = SupermarketOverview(
        slug="savegnago",
        name="Savegnago",
        stores=1,
        categories=2,
        products=10,
        active_offers=10,
        last_run=None,
        active_products=10,
        active_with_ean=5,
        active_with_image=8,
        active_standardized=4,
        catalog_reference_count=398,
    )
    rendered = summary_markup(
        overview,
        Path("data/offers.db"),
        sitemap_cache_age_seconds=7200.0,
    )
    assert "5/10 (50%)" in rendered
    assert "8/10 (80%)" in rendered
    assert "4/10 (40%)" in rendered
    assert "398" in rendered
    assert "2h" in rendered
