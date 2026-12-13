"""Unit tests for flyer band extraction caching, resumption, and deterministic merge."""

import sqlite3
from collections.abc import Iterator

import pytest

from app.domain.exceptions import CollectorError
from app.domain.schemas import FlyerBandExtraction, FlyerItemExtraction, RawExtraction
from app.persistence.database import connect, init_db
from app.persistence.repositories import (
    ScrapeExtractionRepository,
    ScrapeRunRepository,
    SupermarketRepository,
)
from app.processing.flyer_extractor import (
    extract_flyer_bands_with_cache,
    merge_band_extractions,
)
from app.processing.pdf_slicer import PdfBand


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    """Provide an initialized in-memory database."""
    connection = connect(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


class FakeVisionExtractor:
    """Fake multimodal extractor for offline caching and resumption tests."""

    def __init__(self, responses: dict[tuple[int, int], FlyerBandExtraction | Exception]) -> None:
        """Store scripted responses or exceptions per `(page_number, band_index)`."""
        self.model_name = "gemini-2.5-flash"
        self.prompt_version = "v1"
        self.parser_version = "v1"
        self._responses = responses
        self.calls: list[tuple[int, int]] = []

    async def extract_band(
        self,
        band: PdfBand,
        *,
        campaign_title: str | None = None,
    ) -> FlyerBandExtraction:
        """Return the scripted extraction or raise the scripted error."""
        key = (band.page_number, band.band_index)
        self.calls.append(key)
        outcome = self._responses[key]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _band(page: int, index: int) -> PdfBand:
    """Build a minimal synthetic PDF band."""
    return PdfBand(
        page_number=page,
        band_index=index,
        image_bytes=b"\x89PNG\r\n\x1a\n",
        width=100,
        height=100,
    )


async def test_extract_flyer_bands_resumes_failed_band_and_reuses_cache(
    conn: sqlite3.Connection,
) -> None:
    """Persist per-band extractions, resume only failed bands, and reuse full cache."""
    supermarket_id = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://jauservesupermercados.com.br", "Sao Carlos"
    )
    runs = ScrapeRunRepository(conn)
    repo = ScrapeExtractionRepository(conn)
    bands = [_band(1, 0), _band(1, 1)]

    # Run 1: band (1, 0) succeeds, band (1, 1) fails.
    run1 = runs.start(supermarket_id)
    extractor1 = FakeVisionExtractor(
        {
            (1, 0): FlyerBandExtraction(
                items=[FlyerItemExtraction(name="Arroz 5kg", regular_price=18.90)],
                pdf_valid_until="2026-12-13",
            ),
            (1, 1): RuntimeError("429 rate limit"),
        }
    )
    with pytest.raises(CollectorError):
        await extract_flyer_bands_with_cache(
            bands,
            extractor=extractor1,
            extraction_repo=repo,
            scrape_run_id=run1,
            supermarket_id=supermarket_id,
            payload_sha256="pdf-sha-1",
            source_url="https://example.com/flyer.pdf",
            file_path="data/flyers/jauserve/pdf-sha-1.pdf",
            file_size_bytes=1234,
            campaign_key="weekend",
            html_valid_until="2026-12-13",
            on_band_persisted=conn.commit,
        )
    assert sorted(extractor1.calls) == [(1, 0), (1, 1)]
    assert len(repo.list_by_run(run1)) == 2

    # Run 2: only band (1, 1) is retried; band (1, 0) comes from cache.
    run2 = runs.start(supermarket_id)
    extractor2 = FakeVisionExtractor(
        {
            (1, 0): RuntimeError("should not be called"),
            (1, 1): FlyerBandExtraction(
                items=[FlyerItemExtraction(name="Feijao 1kg", regular_price=6.99)],
                pdf_valid_until="2026-12-13",
            ),
        }
    )
    resumed = await extract_flyer_bands_with_cache(
        bands,
        extractor=extractor2,
        extraction_repo=repo,
        scrape_run_id=run2,
        supermarket_id=supermarket_id,
        payload_sha256="pdf-sha-1",
        source_url="https://example.com/flyer.pdf",
        file_path="data/flyers/jauserve/pdf-sha-1.pdf",
        file_size_bytes=1234,
        campaign_key="weekend",
        html_valid_until="2026-12-13",
        on_band_persisted=conn.commit,
    )
    assert extractor2.calls == [(1, 1)]
    assert len(resumed) == 2

    # Run 3: all bands cached -> zero LLM calls.
    run3 = runs.start(supermarket_id)
    extractor3 = FakeVisionExtractor({})
    cached = await extract_flyer_bands_with_cache(
        bands,
        extractor=extractor3,
        extraction_repo=repo,
        scrape_run_id=run3,
        supermarket_id=supermarket_id,
        payload_sha256="pdf-sha-1",
        source_url="https://example.com/flyer.pdf",
        file_path="data/flyers/jauserve/pdf-sha-1.pdf",
        file_size_bytes=1234,
        campaign_key="weekend",
        html_valid_until="2026-12-13",
    )
    assert extractor3.calls == []
    assert [ext.items[0].name for _, ext in cached] == ["Arroz 5kg", "Feijao 1kg"]


def test_merge_band_extractions_deduplicates_and_flags_review_rules() -> None:
    """Apply composite dedup and deterministic `needs_review` rules."""
    b0 = _band(1, 0)
    b1 = _band(1, 1)
    band_results = [
        (
            b0,
            FlyerBandExtraction(
                pdf_valid_from="2026-12-11",
                pdf_valid_until="2026-12-14",
                items=[
                    FlyerItemExtraction(
                        name="Orquidea Phalaenopsis Pote 12",
                        unit="un",
                        regular_price=32.98,
                        only_stores=["10", "22", "32"],
                        store_scope="specific",
                    ),
                    FlyerItemExtraction(
                        name="Cafe Torrado 500g",
                        unit="un",
                        regular_price=15.90,
                        club_price=16.50,
                        club_type="jauserve_plus",
                    ),
                ],
            ),
        ),
        (
            b1,
            FlyerBandExtraction(
                pdf_valid_from="2026-12-11",
                pdf_valid_until="2026-12-14",
                items=[
                    # Same product & price in overlapping band -> deduplicated cleanly
                    FlyerItemExtraction(
                        name="Orquidea Phalaenopsis Pote 12",
                        unit="un",
                        regular_price=32.98,
                        only_stores=["10", "22", "32"],
                        store_scope="specific",
                    ),
                    # Distinct variant (Pote 15) -> preserved
                    FlyerItemExtraction(
                        name="Orquidea Phalaenopsis Pote 15",
                        unit="un",
                        regular_price=34.98,
                    ),
                    # Overlapping conflict: Cafe Torrado 500g with different regular_price
                    FlyerItemExtraction(
                        name="Cafe Torrado 500g",
                        unit="un",
                        regular_price=14.90,
                        confidence=0.55,
                        store_scope="unknown",
                    ),
                ],
            ),
        ),
    ]

    merged = merge_band_extractions(
        band_results,
        html_valid_until="2026-12-13",
        known_store_numbers=["06", "07", "09", "10", "13", "18", "22", "32"],
        confidence_threshold=0.70,
    )

    assert len(merged) == 4
    by_key = {(m.item.name, m.item.regular_price): m for m in merged}

    # Date mismatch flags every item in the flyer
    pote12 = by_key[("Orquidea Phalaenopsis Pote 12", 32.98)]
    assert pote12.needs_review is True
    assert "html_valid_until != pdf_valid_until" in (pote12.review_reason or "")

    # Conflicting price, club_price >= regular_price, low confidence, and unknown scope flagged
    cafe_bad = by_key[("Cafe Torrado 500g", 15.90)]
    assert "club_price >= regular_price" in (cafe_bad.review_reason or "")
    assert "conflicting prices across overlapping bands" in (cafe_bad.review_reason or "")

    cafe_conflict = by_key[("Cafe Torrado 500g", 14.90)]
    assert "low extraction confidence" in (cafe_conflict.review_reason or "")
    assert "unknown store scope" in (cafe_conflict.review_reason or "")
    assert "conflicting prices across overlapping bands" in (cafe_conflict.review_reason or "")


def test_merge_ignores_past_year_guess_when_month_day_matches_html() -> None:
    """Do not flag a date mismatch when a yearless flyer guesses a past year."""
    merged = merge_band_extractions(
        [
            (
                _band(1, 0),
                FlyerBandExtraction(
                    pdf_valid_until="2023-12-13",
                    items=[FlyerItemExtraction(name="Arroz 5kg", regular_price=18.90)],
                ),
            ),
            (
                _band(1, 1),
                FlyerBandExtraction(
                    pdf_valid_until="2026-12-13",
                    items=[FlyerItemExtraction(name="Feijao 1kg", regular_price=6.99)],
                ),
            ),
        ],
        html_valid_until="2026-12-13",
    )
    assert all(not item.needs_review for item in merged)
    assert all(item.pdf_valid_until == "2026-12-13" for item in merged)


def test_merge_propagates_campaign_only_stores_and_item_fields() -> None:
    """Propagate band-level `campaign_only_stores` and optional item fields."""
    merged = merge_band_extractions(
        [
            (
                _band(1, 0),
                FlyerBandExtraction(
                    pdf_valid_until="2026-12-20",
                    campaign_only_stores=["29", "35"],
                    items=[
                        FlyerItemExtraction(
                            name="Stella Pure Gold 350ml",
                            regular_price=5.99,
                            club_price=4.69,
                            club_type="save_ganhe",
                            min_quantity=8,
                            item_valid_until="2026-12-12",
                        )
                    ],
                ),
            )
        ],
        known_store_numbers=["29", "33", "35"],
    )
    assert len(merged) == 1
    assert merged[0].campaign_only_stores == ("29", "35")
    assert merged[0].item.min_quantity == 8
    assert merged[0].item.item_valid_until == "2026-12-12"


def test_gemini_extractor_appends_extra_instructions() -> None:
    """Append `extra_instructions` without mutating the default prompt version."""
    from app.processing.flyer_extractor import PROMPT_VERSION, GeminiFlyerExtractor

    default_extractor = GeminiFlyerExtractor(api_key=None)
    assert default_extractor.prompt_version == PROMPT_VERSION

    custom_extractor = GeminiFlyerExtractor(
        api_key=None,
        prompt_version="supertonin-v1",
        extra_instructions="Treat Meu Tonin blue badges as club_type='meu_tonin'.",
    )
    assert custom_extractor.prompt_version == "supertonin-v1"
    assert "Treat Meu Tonin blue badges" in custom_extractor._prompt
    assert "non-club price" in custom_extractor._prompt


def test_merge_validates_combos_and_propagates_online_only() -> None:
    """Flag invalid combo prices and propagate `is_online_only` across bands."""
    merged = merge_band_extractions(
        [
            (
                _band(1, 0),
                FlyerBandExtraction(
                    is_online_only=True,
                    items=[
                        FlyerItemExtraction(
                            name="Beats LN 269ml",
                            regular_price=7.95,
                            min_quantity=6,
                            combo_unit_price=5.30,
                            combo_description="Leve 6 Pague 4",
                        ),
                        FlyerItemExtraction(
                            name="Cerveja Combo Sem Preco Regular",
                            regular_price=None,
                            min_quantity=6,
                            combo_unit_price=4.99,
                        ),
                        FlyerItemExtraction(
                            name="Suco Combo Invalido",
                            regular_price=5.00,
                            min_quantity=4,
                            combo_unit_price=5.50,
                        ),
                    ],
                ),
            ),
            (
                _band(1, 1),
                FlyerBandExtraction(is_online_only=False, items=[]),
            ),
        ]
    )
    by_name = {m.item.name: m for m in merged}
    assert all(m.is_online_only for m in merged)
    assert by_name["Beats LN 269ml"].needs_review is False
    assert (
        by_name["Cerveja Combo Sem Preco Regular"].review_reason
        == "combo offer missing regular unit price"
    )
    assert by_name["Suco Combo Invalido"].review_reason == "combo_unit_price >= regular_price"


async def test_gemini_extractor_passes_thinking_level() -> None:
    """Pass ThinkingConfig with thinking_level when set and omit it when None."""
    from types import SimpleNamespace

    from google.genai import types

    from app.processing.flyer_extractor import GeminiFlyerExtractor

    captured_configs: list[object] = []

    class _FakeModels:
        """Fake async Gemini models namespace capturing request configs."""

        async def generate_content(
            self,
            *,
            model: str,
            contents: object,
            config: object,
        ) -> object:
            """Capture config and return an empty parsed band extraction."""
            captured_configs.append(config)
            return SimpleNamespace(parsed=FlyerBandExtraction(items=[]))

    fake_client = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))

    default_extractor = GeminiFlyerExtractor(api_key="test-key")
    default_extractor._client = fake_client
    await default_extractor.extract_band(_band(1, 0))

    disabled_config_extractor = GeminiFlyerExtractor(api_key="test-key", thinking_level=None)
    disabled_config_extractor._client = fake_client
    await disabled_config_extractor.extract_band(_band(1, 1))

    assert captured_configs[0].thinking_config is not None
    assert captured_configs[0].thinking_config.thinking_level == types.ThinkingLevel.MINIMAL
    assert captured_configs[1].thinking_config is None


async def test_extract_flyer_bands_logs_cache_and_band_counters(
    conn: sqlite3.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log cache breakdown, per-band progress counters, and summary metrics."""
    import logging

    from app.processing.flyer_extractor import BandExtractionSummary

    sm_id = SupermarketRepository(conn).upsert(
        "jauserve", "Jau Serve", "https://www.jauserve.com.br", "Sao Carlos"
    )
    run_id = ScrapeRunRepository(conn).start(sm_id)
    repo = ScrapeExtractionRepository(conn)
    repo.insert(
        RawExtraction(
            scrape_run_id=run_id,
            supermarket_id=sm_id,
            channel="physical",
            campaign_key="camp-log",
            extraction_type="flyer_pdf_band",
            source_url="https://example.com/flyer.pdf",
            page_number=1,
            band_index=0,
            payload_sha256="sha-log-1",
            model_name="gemini-2.5-flash",
            prompt_version="v1",
            parser_version="v1",
            status="success",
            raw_payload=FlyerBandExtraction(
                items=[FlyerItemExtraction(name="Item 1", regular_price=5.0)]
            ).model_dump_json(),
        )
    )
    repo.insert(
        RawExtraction(
            scrape_run_id=run_id,
            supermarket_id=sm_id,
            channel="physical",
            campaign_key="camp-log",
            extraction_type="flyer_pdf_band",
            source_url="https://example.com/flyer.pdf",
            page_number=1,
            band_index=1,
            payload_sha256="sha-log-1",
            model_name="gemini-2.5-flash",
            prompt_version="v1",
            parser_version="v1",
            status="failed",
            error="timeout",
            raw_payload='{"error": "timeout"}',
        )
    )

    extractor = FakeVisionExtractor(
        responses={
            (1, 1): FlyerBandExtraction(
                items=[FlyerItemExtraction(name="Item 2", regular_price=7.0)]
            ),
            (1, 2): FlyerBandExtraction(items=[]),
        }
    )
    summaries: list[BandExtractionSummary] = []

    with caplog.at_level(logging.INFO, logger="app.processing.flyer_extractor"):
        await extract_flyer_bands_with_cache(
            [_band(1, 0), _band(1, 1), _band(1, 2)],
            extractor=extractor,
            extraction_repo=repo,
            scrape_run_id=run_id,
            supermarket_id=sm_id,
            payload_sha256="sha-log-1",
            source_url="https://example.com/flyer.pdf",
            file_path=None,
            file_size_bytes=1024,
            campaign_key="camp-log",
            on_summary=summaries.append,
        )

    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "[camp-log] Band cache: 1/3 cached, 2 pending (fresh=1, retry=1)" in messages
    assert "Band 2/3 (p1b1): 1 items" in messages
    assert "Band 3/3 (p1b2): 0 items" in messages
    assert len(summaries) == 1
    assert summaries[0].cached_bands == 1
    assert summaries[0].resumed_failed_bands == 1
    assert summaries[0].llm_calls == 2


def test_merge_band_extractions_keeps_brand_in_name_and_deduplicates() -> None:
    """Overlapping bands with/without brand in title should merge keeping the brand."""
    merged = merge_band_extractions(
        [
            (
                _band(1, 0),
                FlyerBandExtraction(
                    items=[
                        FlyerItemExtraction(
                            name="Semolina Pasta",
                            brand="Basilar",
                            unit="400g",
                            regular_price=2.95,
                            confidence=0.95,
                        ),
                        FlyerItemExtraction(
                            name="Chicken Fillet",
                            brand="BrandA or BrandB",
                            unit="kg",
                            regular_price=19.90,
                        ),
                    ]
                ),
            ),
            (
                _band(1, 1),
                FlyerBandExtraction(
                    items=[
                        FlyerItemExtraction(
                            name="Semolina Pasta Basilar",
                            brand="Basilar",
                            unit="400g",
                            regular_price=2.95,
                            confidence=1.0,
                        )
                    ]
                ),
            ),
        ]
    )

    assert len(merged) == 2
    pasta = next(m for m in merged if m.item.brand == "Basilar")
    assert pasta.item.name == "Semolina Pasta Basilar"
    assert pasta.item.confidence == 1.0
    chicken = next(m for m in merged if m.item.brand == "BrandA or BrandB")
    assert chicken.item.name == "Chicken Fillet"
