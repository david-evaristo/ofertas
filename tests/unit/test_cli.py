"""Unit tests for the CLI collection logging and enriched output."""

import json
from pathlib import Path

from pytest import CaptureFixture, MonkeyPatch

from app import cli
from app.config import Settings
from app.processing.flyer_extractor import CampaignCollectionSummary, CollectionTelemetry
from app.services.ingestion import IngestionReport


def test_cli_collect_json_writes_log_file_and_enriched_summary(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture[str],
) -> None:
    """Emit valid JSON on stdout while writing correlation logs to `data/logs`."""
    log_dir = tmp_path / "logs"
    db_path = tmp_path / "offers.db"
    settings = Settings(
        database_path=db_path,
        log_dir=log_dir,
        log_to_file=True,
        log_level="INFO",
    )

    telemetry = CollectionTelemetry(
        campaigns_discovered=2,
        campaigns_selected=1,
        campaigns_skipped=["online-only"],
        campaigns=[
            CampaignCollectionSummary(
                campaign_key="weekly-1",
                title="Weekly Deals",
                pdf_sha256="abcdef1234567890",
                pdf_size_bytes=2048,
                pdf_cached=False,
                page_count=1,
                bands_total=4,
                bands_cached=2,
                bands_llm=2,
                bands_resumed_failed=0,
                raw_items=15,
                merged_items=12,
                offers_emitted=12,
                skipped_online_only=False,
                skipped_store_scope=0,
                needs_review_count=1,
                review_reasons={"low extraction confidence": 1},
                valid_from="2026-12-10",
                valid_until="2026-12-15",
                elapsed_seconds=3.45,
            )
        ],
        enriched_offers=5,
        enriched_ean=3,
        enriched_image_url=5,
        physical_ean_coverage=0.25,
        physical_image_coverage=0.5,
        physical_brand_coverage=0.75,
        image_source_online=3,
        image_source_crop=2,
    )
    fake_report = IngestionReport(
        supermarket_slug="savegnago",
        store_region_key=None,
        run_id=7,
        status="success",
        items_found=12,
        items_new=8,
        items_updated=4,
        items_deactivated=1,
        parse_errors=0,
        elapsed_seconds=4.12,
        collect_seconds=3.55,
        persist_seconds=0.52,
        needs_review_count=1,
        club_offers_count=3,
        telemetry=telemetry,
    )

    async def _fake_run_collection(conn, slug, *, settings):
        return fake_report

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "run_collection", _fake_run_collection)

    exit_code = cli.main(["collect", "savegnago-physical", "--json"])
    assert exit_code == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out.strip())
    assert payload["slug"] == "savegnago"
    assert payload["run_id"] == 7
    assert payload["needs_review_count"] == 1
    assert payload["club_offers_count"] == 3
    assert payload["elapsed_seconds"] == 4.12
    assert payload["enrichment"]["matched_offers"] == 5
    assert payload["enrichment"]["physical_ean_coverage"] == 0.25
    assert payload["enrichment"]["physical_image_coverage"] == 0.5
    assert payload["enrichment"]["physical_brand_coverage"] == 0.75
    assert payload["enrichment"]["image_source_online"] == 3
    assert payload["enrichment"]["image_source_crop"] == 2
    assert len(payload["campaigns"]) == 1
    assert payload["campaigns"][0]["campaign_key"] == "weekly-1"

    log_files = list(log_dir.glob("collect_savegnago-physical_*.log"))
    assert len(log_files) == 1
    assert payload["log_file"] == str(log_files[0])
    log_text = log_files[0].read_text(encoding="utf-8")
    assert "[savegnago-physical]" in log_text
    assert "Collection command finished for savegnago" in log_text


def test_build_campaign_summary_serializes_datetime_validity(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture[str],
) -> None:
    """Ensure datetime `valid_from`/`valid_until` values serialize cleanly to JSON."""
    from datetime import UTC, datetime

    from app.domain.schemas import RawOffer
    from app.processing.flyer_extractor import BandExtractionSummary, build_campaign_summary

    summary = build_campaign_summary(
        campaign_key="weekly-dt",
        title="Weekly Deals",
        pdf_sha256="abcdef12",
        pdf_size_bytes=1024,
        pdf_cached=True,
        page_count=1,
        band_summary=BandExtractionSummary(
            total_bands=2,
            cached_bands=2,
            pending_bands=0,
            resumed_failed_bands=0,
            llm_calls=0,
            failed_bands=0,
            raw_items_extracted=1,
            elapsed_seconds=0.1,
        ),
        merged_items=[],
        offers=[
            RawOffer(
                supermarket_slug="supertonin",
                name="Cafe 500g",
                raw_current_price="12.90",
                source_url="https://example.com/flyer.pdf",
                valid_from=datetime(2026, 12, 10, 0, 0, tzinfo=UTC),
                valid_until=datetime(2026, 12, 15, 23, 59, tzinfo=UTC),
            )
        ],
        elapsed_seconds=0.2,
    )
    assert summary.valid_from == "2026-12-10T00:00:00+00:00"
    assert summary.valid_until == "2026-12-15T23:59:00+00:00"

    settings = Settings(
        database_path=tmp_path / "offers.db",
        log_dir=tmp_path / "logs",
        log_to_file=False,
    )
    report = IngestionReport(
        supermarket_slug="supertonin",
        store_region_key=None,
        run_id=8,
        status="success",
        items_found=1,
        items_new=0,
        items_updated=1,
        items_deactivated=0,
        parse_errors=0,
        telemetry=CollectionTelemetry(campaigns=[summary]),
    )

    async def _fake_run(conn, slug, *, settings):
        return report

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "run_collection", _fake_run)

    assert cli.main(["collect", "supertonin-physical", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["campaigns"][0]["valid_until"] == "2026-12-15T23:59:00+00:00"
