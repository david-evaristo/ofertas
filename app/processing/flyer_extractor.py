"""Multimodal flyer band extraction, caching, deduplication, and validation."""

import asyncio
import json
import logging
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

from app.domain.exceptions import CollectorError
from app.domain.schemas import (
    FlyerBandExtraction,
    FlyerItemExtraction,
    RawExtraction,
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
                    logger.warning(
                        "Retrying Gemini band (%d, %d) after attempt %d failed: %s",
                        band.page_number,
                        band.band_index,
                        attempt + 1,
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
) -> list[tuple[PdfBand, FlyerBandExtraction]]:
    """Extract all flyer bands, reusing cached successes and resuming failed bands."""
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

    for band in bands:
        key = (band.page_number, band.band_index)
        cached = cached_by_band.get(key)
        if cached is not None and cached.status == "success":
            results[key] = FlyerBandExtraction.model_validate_json(cached.raw_payload)
        else:
            pending_bands.append(band)

    if pending_bands:
        logger.info(
            "Extracting %d/%d bands for campaign %s (%d cached)",
            len(pending_bands),
            len(bands),
            campaign_key,
            len(results),
        )
    else:
        logger.info(
            "Reusing all %d cached bands for campaign %s (0 LLM calls)",
            len(bands),
            campaign_key,
        )

    failures: list[str] = []

    async def _run_band(band: PdfBand) -> None:
        key = (band.page_number, band.band_index)
        can_persist = (
            extraction_repo is not None
            and scrape_run_id is not None
            and supermarket_id is not None
        )
        try:
            extracted = await extractor.extract_band(band, campaign_title=campaign_title)
            results[key] = extracted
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
    deduped: dict[tuple[str, str, Decimal | None], tuple[int, FlyerItemExtraction, list[str]]] = {}
    campaign_only_stores: list[str] = []
    is_online_only = any(ext.is_online_only for _, ext in band_results)

    for band, extraction in band_results:
        for store_code in _normalize_store_list(extraction.campaign_only_stores):
            if store_code not in campaign_only_stores:
                campaign_only_stores.append(store_code)
        for item in extraction.items:
            norm_name = _normalize_key_part(item.name)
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
                update={"only_stores": only_stores, "exclude_stores": exclude_stores}
            )

            product_key = (norm_name, norm_unit)
            prices_by_product.setdefault(product_key, set()).add(reg_price)

            composite_key = (norm_name, norm_unit, reg_price)
            existing = deduped.get(composite_key)
            if existing is None:
                deduped[composite_key] = (band.page_number, normalized_item, reasons)
            else:
                prev_page, prev_item, prev_reasons = existing
                for reason in reasons:
                    _append_reason(prev_reasons, reason)
                if normalized_item.confidence > prev_item.confidence:
                    deduped[composite_key] = (band.page_number, normalized_item, prev_reasons)
                else:
                    deduped[composite_key] = (prev_page, prev_item, prev_reasons)

    merged: list[MergedFlyerItem] = []
    for (norm_name, norm_unit, _), (page_number, item, reasons) in deduped.items():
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
            )
        )

    return merged
