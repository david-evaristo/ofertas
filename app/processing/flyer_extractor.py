"""Multimodal flyer band extraction, caching, deduplication, and validation."""

import asyncio
import json
import logging
import random
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from time import monotonic
from typing import Protocol

from app.domain.exceptions import CollectorError
from app.domain.schemas import (
    FlyerBandExtraction,
    FlyerItemExtraction,
    RawExtraction,
    RawOffer,
)
from app.persistence.repositories import ScrapeExtractionRepository
from app.processing.normalizer import _normalize_key_part
from app.processing.pdf_slicer import PdfBand

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
PARSER_VERSION = "v1"

_TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_SPACE_RE = re.compile(r"\s+")

_EXTRACTION_PROMPT = """
You are extracting structured retail offers from a Brazilian supermarket flyer image band.
Extract every product offer whose name and price are legible in this band.
Rules:
1. `regular_price` must be the price available to all customers (non-club price).
2. If there is a conditional loyalty/card price (e.g. "Clube Plus", "Jaú Serve Plus", "JS Card"),
   put that lower price in `club_price` and set `club_type` to "jauserve_plus" or "js_card".
   If an offer is exclusively for club members with no non-club price, set `requires_membership`
   to true and put the price in `club_price` (leave `regular_price` null).
3. Extract `previous_price` only if an explicit "de R$ X por R$ Y" price is shown.
4. Extract `limit_per_customer` (e.g. "3 unidades por cliente") if stated.
5. Extract store restrictions: if a badge or note says "somente lojas ..." put 2-digit store
   numbers in `only_stores` and set `store_scope` to "specific"; if it says "exceto lojas ..."
   put 2-digit numbers in `exclude_stores` and set `store_scope` to "specific"; otherwise set
   `store_scope` to "all" (or "unknown" if a restriction is illegible).
6. Extract `pdf_valid_from` and `pdf_valid_until` in ISO YYYY-MM-DD format if visible.
7. Provide a realistic `confidence` score between 0.0 and 1.0.
""".strip()


@dataclass(frozen=True)
class BandExtractionSummary:
    """Operational metrics for one campaign's band extraction pass."""

    total_bands: int
    cached_bands: int
    pending_bands: int
    resumed_failed_bands: int
    llm_calls: int
    failed_bands: int
    raw_items_extracted: int
    elapsed_seconds: float


@dataclass(frozen=True)
class CampaignCollectionSummary:
    """Structured summary of one physical flyer campaign collection."""

    campaign_key: str
    title: str
    pdf_sha256: str
    pdf_size_bytes: int
    pdf_cached: bool
    page_count: int
    bands_total: int
    bands_cached: int
    bands_llm: int
    bands_resumed_failed: int
    raw_items: int
    merged_items: int
    offers_emitted: int
    skipped_online_only: bool
    skipped_store_scope: int
    needs_review_count: int
    review_reasons: dict[str, int]
    valid_from: str | None
    valid_until: str | None
    elapsed_seconds: float


@dataclass
class CollectionTelemetry:
    """Aggregated operational telemetry produced by a collector run."""

    campaigns_discovered: int = 0
    campaigns_selected: int = 0
    campaigns_skipped: list[str] = field(default_factory=list)
    campaigns: list[CampaignCollectionSummary] = field(default_factory=list)
    enriched_offers: int = 0
    enriched_ean: int = 0
    enriched_image_url: int = 0
    expired_pdfs_removed: int = 0
    physical_ean_coverage: float = 0.0
    physical_image_coverage: float = 0.0
    physical_brand_coverage: float = 0.0
    image_source_online: int = 0
    image_source_crop: int = 0
    bbox_present: int = 0
    bbox_rejected: int = 0
    image_crop_added: int = 0
    image_crop_skipped: int = 0
    image_crop_rejected: int = 0


def _format_size_mb(size_bytes: int) -> str:
    """Format byte sizes into a compact human-readable KB/MB string."""
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f}MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f}KB"
    return f"{size_bytes}B"


def log_flyer_discovery(
    target_logger: logging.Logger,
    *,
    listing_url: str,
    discovered_keys: Sequence[str],
    selected_keys: Sequence[str],
) -> list[str]:
    """Log discovered vs. enabled flyer campaigns and return skipped keys."""
    selected_set = set(selected_keys)
    skipped_keys = [key for key in discovered_keys if key not in selected_set]
    target_logger.info(
        "Discovered %d flyer(s) at %s; selected %d: %s; skipped %d: %s",
        len(discovered_keys),
        listing_url,
        len(selected_keys),
        list(selected_keys),
        len(skipped_keys),
        skipped_keys,
    )
    return skipped_keys


def log_campaign_start(
    target_logger: logging.Logger,
    *,
    index: int,
    total: int,
    campaign_key: str,
    title: str,
    valid_until: str | None,
    pdf_url: str,
) -> None:
    """Log the start of a physical flyer campaign."""
    target_logger.info(
        "[campaign %d/%d] %s (valid_until=%s)",
        index,
        total,
        campaign_key,
        valid_until or "unknown",
    )
    target_logger.debug("[%s] title=%r url=%s", campaign_key, title, pdf_url)


def log_campaign_pdf_ready(
    target_logger: logging.Logger,
    *,
    campaign_key: str,
    sha256: str,
    size_bytes: int,
    pdf_cached: bool,
    bands: Sequence[PdfBand],
    dpi: int,
    image_format: str,
    download_seconds: float,
    slice_seconds: float,
) -> int:
    """Log downloaded/cached PDF details and return the page count."""
    page_count = len({band.page_number for band in bands})
    target_logger.info(
        "[%s] PDF %s | %s | %dp %db | %.2fs",
        campaign_key,
        "hit" if pdf_cached else "miss",
        _format_size_mb(size_bytes),
        page_count,
        len(bands),
        download_seconds + slice_seconds,
    )
    target_logger.debug(
        "[%s] PDF meta: sha256=%s dpi=%d format=%s download=%.2fs slice=%.2fs",
        campaign_key,
        sha256[:8],
        dpi,
        image_format,
        download_seconds,
        slice_seconds,
    )
    return page_count


class FlyerVisionExtractor(Protocol):
    """Protocol implemented by vision extractors for flyer image bands."""

    model_name: str
    prompt_version: str
    parser_version: str

    async def extract_band(
        self,
        band: PdfBand,
        *,
        campaign_title: str | None = None,
    ) -> FlyerBandExtraction:
        """Extract structured offers from a single rendered PDF band."""


def _is_transient_error(exc: Exception) -> bool:
    """Return whether an exception from the vision API is safe to retry."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status_code, int) and status_code in _TRANSIENT_STATUS_CODES:
        return True
    message = str(exc).lower()
    return any(token in message for token in ("429", "rate limit", "503", "502", "504", "timeout"))


class GeminiFlyerExtractor:
    """Resilient Gemini Structured Output extractor for flyer image bands."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model_name: str = "gemini-2.5-flash",
        max_concurrency: int = 3,
        timeout_seconds: float = 45.0,
        max_retries: int = 3,
        thinking_level: str | None = "minimal",
        prompt_version: str = PROMPT_VERSION,
        parser_version: str = PARSER_VERSION,
        prompt: str | None = None,
        extra_instructions: str | None = None,
    ) -> None:
        """Configure the Gemini client, concurrency semaphore, and retry policy."""
        self.api_key = api_key
        self.model_name = model_name
        self.prompt_version = prompt_version
        self.parser_version = parser_version
        base_prompt = prompt.strip() if prompt else _EXTRACTION_PROMPT
        if extra_instructions and extra_instructions.strip():
            self._prompt = f"{base_prompt}\n\n{extra_instructions.strip()}"
        else:
            self._prompt = base_prompt
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._thinking_level = thinking_level
        self._client: object | None = None

    def _get_client(self) -> object:
        """Lazily create the `google.genai.Client` after validating the API key."""
        if self._client is not None:
            return self._client
        if not self.api_key:
            raise CollectorError("FLYER_LLM_API_KEY is required for Gemini flyer extraction")
        from google import genai

        self._client = genai.Client(api_key=self.api_key)
        return self._client

    async def extract_band(
        self,
        band: PdfBand,
        *,
        campaign_title: str | None = None,
    ) -> FlyerBandExtraction:
        """Call Gemini Structured Output on one band with concurrency, timeout, and retries."""
        from google.genai import types

        client = self._get_client()
        prompt = self._prompt
        if campaign_title:
            prompt = f"{prompt}\nCampaign title: {campaign_title}"

        async with self._semaphore:
            last_error: Exception | None = None
            for attempt in range(self._max_retries + 1):
                try:
                    # Call the Gemini multimodal model with Structured Output so the
                    # response conforms directly to `FlyerBandExtraction` (bounded by
                    # the concurrency semaphore and per-request timeout).
                    response = await asyncio.wait_for(
                        client.aio.models.generate_content(  # type: ignore[attr-defined]
                            model=self.model_name,
                            contents=[
                                prompt,
                                types.Part.from_bytes(
                                    data=band.image_bytes,
                                    mime_type=band.mime_type,
                                ),
                            ],
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json",
                                response_schema=FlyerBandExtraction,
                                temperature=0.1,
                                thinking_config=(
                                    types.ThinkingConfig(thinking_level=self._thinking_level)
                                    if self._thinking_level is not None
                                    else None
                                ),
                            ),
                        ),
                        timeout=self._timeout_seconds,
                    )
                    parsed = getattr(response, "parsed", None)
                    if isinstance(parsed, FlyerBandExtraction):
                        return parsed
                    text = getattr(response, "text", None) or "{}"
                    return FlyerBandExtraction.model_validate_json(text)
                except Exception as exc:  # noqa: BLE001 - retry transient API failures
                    last_error = exc
                    if attempt >= self._max_retries or not _is_transient_error(exc):
                        break
                    delay = min(16.0, float(2**attempt)) + random.uniform(0.0, 0.5)
                    campaign_suffix = f" campaign={campaign_title!r}" if campaign_title else ""
                    logger.warning(
                        "Retrying Gemini band (p%db%d) attempt %d/%d in %.2fs%s: %s",
                        band.page_number,
                        band.band_index,
                        attempt + 1,
                        self._max_retries + 1,
                        delay,
                        campaign_suffix,
                        exc,
                    )
                    await asyncio.sleep(delay)

            raise CollectorError(
                f"Gemini extraction failed for page {band.page_number} band {band.band_index}: "
                f"{last_error}"
            ) from last_error


async def extract_flyer_bands_with_cache(
    bands: Sequence[PdfBand],
    *,
    extractor: FlyerVisionExtractor,
    extraction_repo: ScrapeExtractionRepository | None,
    scrape_run_id: int | None,
    supermarket_id: int | None,
    payload_sha256: str,
    source_url: str,
    file_path: str | None,
    file_size_bytes: int | None,
    campaign_key: str,
    campaign_title: str | None = None,
    html_valid_until: str | None = None,
    on_band_persisted: Callable[[], None] | None = None,
    on_summary: Callable[[BandExtractionSummary], None] | None = None,
) -> list[tuple[PdfBand, FlyerBandExtraction]]:
    """Extract all flyer bands, reusing cached successes and resuming failed bands."""
    started = monotonic()
    cached_by_band: dict[tuple[int, int], RawExtraction] = {}
    if extraction_repo is not None and supermarket_id is not None:
        cached_by_band = extraction_repo.get_latest_by_band(
            supermarket_id=supermarket_id,
            extraction_type="flyer_pdf_band",
            payload_sha256=payload_sha256,
            model_name=extractor.model_name,
            prompt_version=extractor.prompt_version,
            parser_version=extractor.parser_version,
        )

    results: dict[tuple[int, int], FlyerBandExtraction] = {}
    pending_bands: list[PdfBand] = []
    resumed_failed_count = 0

    for band in bands:
        key = (band.page_number, band.band_index)
        cached = cached_by_band.get(key)
        if cached is not None and cached.status == "success":
            results[key] = FlyerBandExtraction.model_validate_json(cached.raw_payload)
        else:
            if cached is not None and cached.status == "failed":
                resumed_failed_count += 1
            pending_bands.append(band)

    total_bands = len(bands)
    cached_count = len(results)
    if pending_bands:
        fresh_count = len(pending_bands) - resumed_failed_count
        retry_note = f", retry={resumed_failed_count}" if resumed_failed_count else ""
        logger.info(
            "[%s] Band cache: %d/%d cached, %d pending (fresh=%d%s) | %s",
            campaign_key,
            cached_count,
            total_bands,
            len(pending_bands),
            fresh_count,
            retry_note,
            extractor.model_name,
        )
    else:
        logger.info(
            "[%s] Band cache: HIT (%d/%d cached, 0 LLM calls) | %s",
            campaign_key,
            cached_count,
            total_bands,
            extractor.model_name,
        )

    completed_count = cached_count
    llm_calls = 0
    failures: list[str] = []

    async def _run_band(band: PdfBand) -> None:
        nonlocal completed_count, llm_calls
        key = (band.page_number, band.band_index)
        can_persist = (
            extraction_repo is not None
            and scrape_run_id is not None
            and supermarket_id is not None
        )
        band_started = monotonic()
        logger.debug(
            "[%s] Sending band (p%db%d, %d bytes) to %s",
            campaign_key,
            band.page_number,
            band.band_index,
            len(band.image_bytes),
            extractor.model_name,
        )
        try:
            extracted = await extractor.extract_band(band, campaign_title=campaign_title)
            results[key] = extracted
            completed_count += 1
            llm_calls += 1
            logger.info(
                "[%s] Band %d/%d (p%db%d): %d items in %.2fs",
                campaign_key,
                completed_count,
                total_bands,
                band.page_number,
                band.band_index,
                len(extracted.items),
                monotonic() - band_started,
            )
            if can_persist:
                assert extraction_repo is not None
                extraction_repo.insert(
                    RawExtraction(
                        scrape_run_id=scrape_run_id,
                        supermarket_id=supermarket_id,
                        channel="physical",
                        campaign_key=campaign_key,
                        extraction_type="flyer_pdf_band",
                        source_url=source_url,
                        file_path=file_path,
                        file_size_bytes=file_size_bytes,
                        page_number=band.page_number,
                        band_index=band.band_index,
                        payload_sha256=payload_sha256,
                        model_name=extractor.model_name,
                        prompt_version=extractor.prompt_version,
                        parser_version=extractor.parser_version,
                        status="success",
                        html_valid_until=html_valid_until,
                        pdf_valid_from=extracted.pdf_valid_from,
                        pdf_valid_until=extracted.pdf_valid_until,
                        raw_payload=extracted.model_dump_json(),
                    )
                )
                if on_band_persisted is not None:
                    on_band_persisted()
        except Exception as exc:  # noqa: BLE001 - persist per-band failure for resumption
            completed_count += 1
            logger.warning(
                "[%s] Band %d/%d FAILED (p%db%d): elapsed=%.2fs error=%s",
                campaign_key,
                completed_count,
                total_bands,
                band.page_number,
                band.band_index,
                monotonic() - band_started,
                exc,
            )
            failures.append(f"p{band.page_number}b{band.band_index}: {exc}")
            if can_persist:
                assert extraction_repo is not None
                extraction_repo.insert(
                    RawExtraction(
                        scrape_run_id=scrape_run_id,
                        supermarket_id=supermarket_id,
                        channel="physical",
                        campaign_key=campaign_key,
                        extraction_type="flyer_pdf_band",
                        source_url=source_url,
                        file_path=file_path,
                        file_size_bytes=file_size_bytes,
                        page_number=band.page_number,
                        band_index=band.band_index,
                        payload_sha256=payload_sha256,
                        model_name=extractor.model_name,
                        prompt_version=extractor.prompt_version,
                        parser_version=extractor.parser_version,
                        status="failed",
                        error=str(exc),
                        html_valid_until=html_valid_until,
                        raw_payload=json.dumps({"error": str(exc)}),
                    )
                )
                if on_band_persisted is not None:
                    on_band_persisted()

    if pending_bands:
        await asyncio.gather(*(_run_band(band) for band in pending_bands))

    raw_items_extracted = sum(len(ext.items) for ext in results.values())
    if on_summary is not None:
        on_summary(
            BandExtractionSummary(
                total_bands=total_bands,
                cached_bands=cached_count,
                pending_bands=len(pending_bands),
                resumed_failed_bands=resumed_failed_count,
                llm_calls=llm_calls,
                failed_bands=len(failures),
                raw_items_extracted=raw_items_extracted,
                elapsed_seconds=monotonic() - started,
            )
        )

    if failures:
        raise CollectorError(
            f"Flyer extraction failed for {len(failures)} band(s) in {campaign_key}: "
            + "; ".join(failures)
        )

    return [(band, results[(band.page_number, band.band_index)]) for band in bands]


@dataclass(frozen=True)
class MergedFlyerItem:
    """Deduplicated flyer item with deterministic validation metadata."""

    item: FlyerItemExtraction
    page_number: int
    pdf_valid_from: str | None
    pdf_valid_until: str | None
    needs_review: bool
    review_reason: str | None
    campaign_only_stores: tuple[str, ...] = ()
    is_online_only: bool = False
    band_index: int = 0
    band_clip: tuple[float, float, float, float] | None = None
    item_index: int = 0


def _round_price(value: float | None) -> Decimal | None:
    """Convert an extracted float price into a quantized Decimal when positive."""
    if value is None:
        return None
    dec = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return dec


def _append_reason(reasons: list[str], reason: str) -> None:
    """Append a review reason once, preserving order."""
    if reason not in reasons:
        reasons.append(reason)


_GENERIC_BRAND_KEYS = frozenset({"in-natura", "sem-marca", "diversos", "variados"})


def _ensure_brand_in_name(name: str, brand: str | None) -> str:
    """Append `brand` to `name` when a single concrete brand is missing from it."""
    clean_name = name.strip()
    if not brand:
        return clean_name
    clean_brand = brand.strip()
    lower_brand = clean_brand.lower()
    if (
        not clean_brand
        or "/" in clean_brand
        or " ou " in lower_brand
        or " or " in lower_brand
    ):
        return clean_name
    brand_key = _normalize_key_part(clean_brand)
    if not brand_key or brand_key in _GENERIC_BRAND_KEYS:
        return clean_name
    name_key = _normalize_key_part(clean_name)
    brand_tokens = [token for token in brand_key.split("-") if token]
    name_tokens = set(name_key.split("-"))
    if brand_tokens and all(token in name_tokens for token in brand_tokens):
        return clean_name
    return f"{clean_name} {clean_brand}"


def _normalize_store_list(values: Sequence[str]) -> list[str]:
    """Normalize 2-digit store codes (e.g. '6' -> '06')."""
    normalized: list[str] = []
    for raw in values:
        cleaned = _SPACE_RE.sub("", raw).strip()
        if not cleaned:
            continue
        if cleaned.isdigit() and len(cleaned) == 1:
            cleaned = f"0{cleaned}"
        if cleaned not in normalized:
            normalized.append(cleaned)
    return normalized


def merge_band_extractions(
    band_results: Sequence[tuple[PdfBand, FlyerBandExtraction]],
    *,
    html_valid_until: str | None = None,
    known_store_numbers: Sequence[str] = (),
    confidence_threshold: float = 0.70,
) -> list[MergedFlyerItem]:
    """Merge overlapping band extractions and apply deterministic quality rules."""
    known_set = set(_normalize_store_list(known_store_numbers))

    pdf_valid_from = next(
        (ext.pdf_valid_from for _, ext in band_results if ext.pdf_valid_from),
        None,
    )
    pdf_dates = [ext.pdf_valid_until for _, ext in band_results if ext.pdf_valid_until]
    if html_valid_until and html_valid_until in pdf_dates:
        pdf_valid_until: str | None = html_valid_until
    else:
        pdf_valid_until = pdf_dates[0] if pdf_dates else None

    # Only flag a date mismatch when month/day actually differ (or when the PDF
    # year is not simply a past-year guess on a yearless flyer).
    date_mismatch = False
    if html_valid_until is not None and pdf_valid_until is not None:
        if html_valid_until != pdf_valid_until:
            same_month_day = html_valid_until[5:10] == pdf_valid_until[5:10]
            past_year_guess = pdf_valid_until[:4] < html_valid_until[:4]
            if not (same_month_day and past_year_guess):
                date_mismatch = True

    # Track distinct regular prices seen per (normalized_name, normalized_unit) across bands.
    prices_by_product: dict[tuple[str, str], set[Decimal | None]] = {}
    deduped: dict[
        tuple[str, str, Decimal | None],
        tuple[
            int,
            int,
            tuple[float, float, float, float] | None,
            int,
            FlyerItemExtraction,
            list[str],
        ],
    ] = {}
    campaign_only_stores: list[str] = []
    is_online_only = any(ext.is_online_only for _, ext in band_results)

    for band, extraction in band_results:
        for store_code in _normalize_store_list(extraction.campaign_only_stores):
            if store_code not in campaign_only_stores:
                campaign_only_stores.append(store_code)
        for item_idx, item in enumerate(extraction.items):
            canonical_name = _ensure_brand_in_name(item.name, item.brand)
            norm_name = _normalize_key_part(canonical_name)
            norm_unit = _normalize_key_part(item.unit or "un") or "un"
            reg_price = _round_price(item.regular_price)
            club_price = _round_price(item.club_price)
            combo_price = _round_price(item.combo_unit_price)
            is_combo = item.min_quantity is not None and item.min_quantity > 1

            reasons: list[str] = []
            if date_mismatch:
                _append_reason(reasons, "html_valid_until != pdf_valid_until")

            if reg_price is None or reg_price <= Decimal("0"):
                if is_combo and combo_price is not None and combo_price > Decimal("0"):
                    _append_reason(reasons, "combo offer missing regular unit price")
                else:
                    _append_reason(reasons, "invalid or missing regular price")
            else:
                if club_price is not None and club_price >= reg_price:
                    _append_reason(reasons, "club_price >= regular_price")
                if is_combo and combo_price is not None and combo_price >= reg_price:
                    _append_reason(reasons, "combo_unit_price >= regular_price")

            if item.confidence < confidence_threshold:
                _append_reason(reasons, "low extraction confidence")

            only_stores = _normalize_store_list(item.only_stores)
            exclude_stores = _normalize_store_list(item.exclude_stores)
            if item.store_scope == "unknown":
                _append_reason(reasons, "unknown store scope")
            elif known_set:
                # Only flag only_stores if none of them are recognized, or if unknown codes appear
                unknown_only = [s for s in only_stores if s not in known_set]
                if unknown_only and not any(s in known_set for s in only_stores):
                    _append_reason(reasons, "unrecognized store in only_stores")

            normalized_item = item.model_copy(
                update={
                    "name": canonical_name,
                    "only_stores": only_stores,
                    "exclude_stores": exclude_stores,
                }
            )

            product_key = (norm_name, norm_unit)
            prices_by_product.setdefault(product_key, set()).add(reg_price)

            composite_key = (norm_name, norm_unit, reg_price)
            existing = deduped.get(composite_key)
            if existing is None:
                deduped[composite_key] = (
                    band.page_number,
                    band.band_index,
                    band.clip,
                    item_idx,
                    normalized_item,
                    reasons,
                )
            else:
                (
                    prev_page,
                    prev_band_idx,
                    prev_clip,
                    prev_item_idx,
                    prev_item,
                    prev_reasons,
                ) = existing
                for reason in reasons:
                    _append_reason(prev_reasons, reason)
                if normalized_item.confidence > prev_item.confidence:
                    deduped[composite_key] = (
                        band.page_number,
                        band.band_index,
                        band.clip,
                        item_idx,
                        normalized_item,
                        prev_reasons,
                    )
                else:
                    deduped[composite_key] = (
                        prev_page,
                        prev_band_idx,
                        prev_clip,
                        prev_item_idx,
                        prev_item,
                        prev_reasons,
                    )

    merged: list[MergedFlyerItem] = []
    for (norm_name, norm_unit, _), (
        page_number,
        band_index,
        band_clip,
        item_index,
        item,
        reasons,
    ) in deduped.items():
        distinct_prices = {
            price
            for price in prices_by_product.get((norm_name, norm_unit), set())
            if price is not None
        }
        if len(distinct_prices) > 1:
            _append_reason(reasons, "conflicting prices across overlapping bands")

        merged.append(
            MergedFlyerItem(
                item=item,
                page_number=page_number,
                pdf_valid_from=pdf_valid_from,
                pdf_valid_until=pdf_valid_until,
                needs_review=bool(reasons),
                review_reason="; ".join(reasons) if reasons else None,
                campaign_only_stores=tuple(campaign_only_stores),
                is_online_only=is_online_only,
                band_index=band_index,
                band_clip=band_clip,
                item_index=item_index,
            )
        )

    return merged


def _format_valid_value(value: object) -> str | None:
    """Convert date/datetime/string validity values into an ISO string or None."""
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    return str(value)


def build_campaign_summary(
    *,
    campaign_key: str,
    title: str,
    pdf_sha256: str,
    pdf_size_bytes: int,
    pdf_cached: bool,
    page_count: int,
    band_summary: BandExtractionSummary,
    merged_items: Sequence[MergedFlyerItem],
    offers: Sequence[RawOffer],
    elapsed_seconds: float,
    skipped_online_only: bool = False,
) -> CampaignCollectionSummary:
    """Build structured telemetry for one completed physical flyer campaign."""
    reason_counts: Counter[str] = Counter()
    for offer in offers:
        if offer.needs_review and offer.review_reason:
            for part in offer.review_reason.split(";"):
                reason = part.strip()
                if reason:
                    reason_counts[reason] += 1

    valid_from = _format_valid_value(next((o.valid_from for o in offers if o.valid_from), None))
    valid_until = _format_valid_value(next((o.valid_until for o in offers if o.valid_until), None))
    if valid_from is None and merged_items:
        valid_from = _format_valid_value(merged_items[0].pdf_valid_from)
    if valid_until is None and merged_items:
        valid_until = _format_valid_value(merged_items[0].pdf_valid_until)

    skipped_store_scope = 0 if skipped_online_only else max(0, len(merged_items) - len(offers))
    needs_review_count = sum(1 for offer in offers if offer.needs_review)

    return CampaignCollectionSummary(
        campaign_key=campaign_key,
        title=title,
        pdf_sha256=pdf_sha256,
        pdf_size_bytes=pdf_size_bytes,
        pdf_cached=pdf_cached,
        page_count=page_count,
        bands_total=band_summary.total_bands,
        bands_cached=band_summary.cached_bands,
        bands_llm=band_summary.llm_calls,
        bands_resumed_failed=band_summary.resumed_failed_bands,
        raw_items=band_summary.raw_items_extracted,
        merged_items=len(merged_items),
        offers_emitted=len(offers),
        skipped_online_only=skipped_online_only,
        skipped_store_scope=skipped_store_scope,
        needs_review_count=needs_review_count,
        review_reasons=dict(reason_counts),
        valid_from=valid_from,
        valid_until=valid_until,
        elapsed_seconds=elapsed_seconds,
    )


def log_campaign_summary(
    target_logger: logging.Logger,
    summary: CampaignCollectionSummary,
) -> None:
    """Log a concise one-line summary for a completed flyer campaign."""
    reasons_text = ""
    if summary.review_reasons:
        formatted = ", ".join(
            f"{reason}: {count}" for reason, count in sorted(summary.review_reasons.items())
        )
        reasons_text = f" ({formatted})"
    valid_from_short = summary.valid_from[:10] if summary.valid_from else "?"
    valid_until_short = summary.valid_until[:10] if summary.valid_until else "?"
    valid_range = (
        f"{valid_from_short}..{valid_until_short}"
        if (summary.valid_from or summary.valid_until)
        else "unknown"
    )
    extra_skips = ""
    if summary.skipped_store_scope:
        extra_skips += f" skipped_store={summary.skipped_store_scope}"
    if summary.skipped_online_only:
        extra_skips += " online_only=True"
    target_logger.info(
        "[%s] Done: raw=%d merged=%d offers=%d%s review=%d%s valid=%s (%.2fs)",
        summary.campaign_key,
        summary.raw_items,
        summary.merged_items,
        summary.offers_emitted,
        extra_skips,
        summary.needs_review_count,
        reasons_text,
        valid_range,
        summary.elapsed_seconds,
    )


def compute_enrichment_counts(
    before: Sequence[RawOffer],
    after: Sequence[RawOffer],
) -> tuple[int, int, int]:
    """Return `(matched_offers, enriched_ean, enriched_image_url)` between offer lists."""
    matched = 0
    ean_added = 0
    image_added = 0
    for prev, curr in zip(before, after, strict=False):
        added_ean = prev.ean is None and curr.ean is not None
        added_image = prev.image_url is None and curr.image_url is not None
        if added_ean or added_image:
            matched += 1
        if added_ean:
            ean_added += 1
        if added_image:
            image_added += 1
    return matched, ean_added, image_added


def populate_physical_coverage_telemetry(
    telemetry: CollectionTelemetry,
    offers: Sequence[RawOffer],
    *,
    media_url_prefix: str = "/api/media",
) -> None:
    """Populate physical offer coverage and image source counters on telemetry."""
    total = len(offers)
    if total == 0:
        telemetry.physical_ean_coverage = 0.0
        telemetry.physical_image_coverage = 0.0
        telemetry.physical_brand_coverage = 0.0
        telemetry.image_source_online = 0
        telemetry.image_source_crop = 0
        return

    prefix = media_url_prefix.rstrip("/") + "/"
    ean_count = sum(1 for offer in offers if offer.ean)
    image_count = sum(1 for offer in offers if offer.image_url)
    brand_count = sum(1 for offer in offers if offer.brand and offer.brand.strip())
    crop_count = sum(
        1 for offer in offers if offer.image_url and offer.image_url.startswith(prefix)
    )
    online_count = image_count - crop_count

    telemetry.physical_ean_coverage = round(ean_count / total, 4)
    telemetry.physical_image_coverage = round(image_count / total, 4)
    telemetry.physical_brand_coverage = round(brand_count / total, 4)
    telemetry.image_source_online = online_count
    telemetry.image_source_crop = crop_count


def count_bbox_telemetry(
    band_results: Sequence[tuple[PdfBand, FlyerBandExtraction]],
) -> tuple[int, int]:
    """Return `(bbox_present, bbox_rejected)` across extracted flyer bands."""
    present = 0
    rejected = 0
    for _band, extraction in band_results:
        for item in extraction.items:
            if item.image_bbox is not None:
                present += 1
            elif getattr(item, "_bbox_rejected", False):
                rejected += 1
    return present, rejected
