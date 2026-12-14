"""Collector for Jaú Serve physical store flyers in São Carlos/SP."""

import hashlib
import logging
import sqlite3
from pathlib import Path
from time import monotonic
from urllib.parse import urlparse

import httpx

from app.collectors.base import (
    MISSING_ROBOTS_STATUSES,
    RobotsPolicy,
    SupermarketCollector,
    unrestricted_robots,
)
from app.collectors.jauserve.flyer_parser import (
    JAUSERVE_EXTRACTION_PROMPT,
    JAUSERVE_PROMPT_VERSION,
    cleanup_expired_flyers,
    filter_enabled_campaigns,
    merged_items_to_raw_offer_pairs,
    parse_flyer_listing_html,
)
from app.collectors.registry import registry
from app.config import Settings
from app.domain.exceptions import CollectorError
from app.domain.schemas import RawExtraction, RawOffer
from app.persistence.repositories import ScrapeExtractionRepository
from app.processing.catalog_enrichment import (
    enrich_offers_from_online_catalog,
    load_known_brands,
    load_online_catalog_metadata,
    recover_missing_brands,
)
from app.processing.flyer_crops import crop_flyer_item
from app.processing.flyer_extractor import (
    BandExtractionSummary,
    CollectionTelemetry,
    FlyerVisionExtractor,
    GeminiFlyerExtractor,
    MergedFlyerItem,
    build_campaign_summary,
    compute_enrichment_counts,
    count_bbox_telemetry,
    extract_flyer_bands_with_cache,
    log_campaign_pdf_ready,
    log_campaign_start,
    log_campaign_summary,
    log_flyer_discovery,
    merge_band_extractions,
    populate_physical_coverage_telemetry,
)
from app.processing.pdf_slicer import slice_pdf_to_bands, store_flyer_pdf

logger = logging.getLogger(__name__)


@registry.register("jauserve-physical")
class JauServeFlyerCollector(SupermarketCollector):
    """Collect physical store offers from Jaú Serve PDF flyers for São Carlos."""

    slug = "jauserve-physical"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        vision_extractor: FlyerVisionExtractor | None = None,
    ) -> None:
        """Configure settings and optional injected HTTP/vision clients."""
        super().__init__(settings)
        self._injected_http_client = http_client
        self._vision_extractor = vision_extractor
        self._conn: sqlite3.Connection | None = None
        self._supermarket_id: int | None = None
        self._scrape_run_id: int | None = None

    @property
    def supermarket_slug(self) -> str:
        """Store physical flyer offers under the shared `jauserve` supermarket."""
        # Physical and online offers share the same supermarket row so cross-channel
        # queries and catalog enrichment can join them while `channel` isolates them.
        return "jauserve"

    @property
    def base_url(self) -> str:
        """Return the institutional Jaú Serve website root."""
        parsed = urlparse(self.settings.jauserve_flyers_url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def bind_run_context(
        self,
        conn: sqlite3.Connection,
        supermarket_id: int,
        run_id: int,
    ) -> None:
        """Bind database context for incremental band caching and resumption."""
        self._conn = conn
        self._supermarket_id = supermarket_id
        self._scrape_run_id = run_id

    def _get_vision_extractor(self) -> FlyerVisionExtractor:
        """Return the configured multimodal extractor."""
        if self._vision_extractor is not None:
            return self._vision_extractor
        return GeminiFlyerExtractor(
            api_key=self.settings.flyer_llm_api_key,
            model_name=self.settings.flyer_llm_model,
            max_concurrency=self.settings.flyer_llm_max_concurrency,
            timeout_seconds=self.settings.flyer_llm_timeout_seconds,
            max_retries=self.settings.flyer_llm_max_retries,
            thinking_level=self.settings.flyer_llm_thinking_level,
            prompt_version=JAUSERVE_PROMPT_VERSION,
            prompt=JAUSERVE_EXTRACTION_PROMPT,
        )

    async def _load_robots(self, client: httpx.AsyncClient) -> RobotsPolicy:
        """Fetch and parse `robots.txt` for the flyer host."""
        response = await client.get(self.robots_url)
        if response.status_code in MISSING_ROBOTS_STATUSES:
            return unrestricted_robots(self.user_agent)
        if response.status_code >= 400:
            raise CollectorError(
                f"Failed to fetch robots.txt ({response.status_code}) from {self.robots_url}"
            )
        return RobotsPolicy(response.text, self.user_agent)

    def _record_listing_extraction(
        self,
        *,
        listing_url: str,
        http_status: int,
        html_text: str,
    ) -> None:
        """Persist or queue the raw HTML listing extraction."""
        extraction = RawExtraction(
            scrape_run_id=self._scrape_run_id,
            supermarket_id=self._supermarket_id,
            channel="physical",
            extraction_type="flyer_listing",
            source_url=listing_url,
            http_status=http_status,
            payload_sha256=hashlib.sha256(html_text.encode("utf-8")).hexdigest(),
            status="success",
            raw_payload=html_text,
        )
        if (
            self._conn is not None
            and self._supermarket_id is not None
            and self._scrape_run_id is not None
        ):
            # Commit immediately so raw HTML listings survive mid-run failures.
            ScrapeExtractionRepository(self._conn).insert(extraction)
            self._conn.commit()
        else:
            self.extractions.append(extraction)

    async def collect(self) -> list[RawOffer]:
        """Download active São Carlos flyers, extract offers, and return raw offers."""
        listing_url = self.settings.jauserve_flyers_url
        self.ensure_same_site(listing_url)

        owns_client = self._injected_http_client is None
        client = self._injected_http_client or httpx.AsyncClient(
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
            timeout=self.settings.scraper_timeout_ms / 1000.0,
        )

        try:
            robots = await self._load_robots(client)
            robots.ensure_allowed(listing_url)

            listing_resp = await client.get(listing_url)
            if listing_resp.status_code >= 400:
                raise CollectorError(
                    f"Failed to fetch flyer listing ({listing_resp.status_code}): {listing_url}"
                )
            self._record_listing_extraction(
                listing_url=listing_url,
                http_status=listing_resp.status_code,
                html_text=listing_resp.text,
            )

            discovered = parse_flyer_listing_html(listing_resp.text, listing_url=listing_url)
            selected = filter_enabled_campaigns(
                discovered,
                self.settings.jauserve_enabled_campaigns,
            )
            skipped_keys = log_flyer_discovery(
                logger,
                listing_url=listing_url,
                discovered_keys=[item.campaign_key for item in discovered],
                selected_keys=[item.campaign_key for item in selected],
            )
            telemetry = CollectionTelemetry(
                campaigns_discovered=len(discovered),
                campaigns_selected=len(selected),
                campaigns_skipped=skipped_keys,
            )

            extractor = self._get_vision_extractor()
            extraction_repo = (
                ScrapeExtractionRepository(self._conn) if self._conn is not None else None
            )
            all_offers: list[RawOffer] = []
            crop_contexts: list[tuple[Path, str, MergedFlyerItem]] = []

            for campaign_idx, item in enumerate(selected, start=1):
                campaign_started = monotonic()
                log_campaign_start(
                    logger,
                    index=campaign_idx,
                    total=len(selected),
                    campaign_key=item.campaign_key,
                    title=item.title,
                    valid_until=item.html_valid_until,
                    pdf_url=item.pdf_url,
                )
                self.ensure_same_site(item.pdf_url)
                robots.ensure_allowed(item.pdf_url)

                download_started = monotonic()
                pdf_resp = await client.get(item.pdf_url)
                if pdf_resp.status_code >= 400:
                    raise CollectorError(
                        f"Failed to download flyer PDF ({pdf_resp.status_code}): {item.pdf_url}"
                    )
                download_seconds = monotonic() - download_started

                sha256, pdf_path, size_bytes, pdf_cached = store_flyer_pdf(
                    pdf_resp.content,
                    self.settings.flyer_storage_dir,
                    supermarket_slug=self.supermarket_slug,
                )
                # Slice into overlapping horizontal bands because flyer PDFs are rasterized
                # full-page images; overlap prevents items near band edges from being cut off.
                slice_started = monotonic()
                bands = slice_pdf_to_bands(
                    pdf_path,
                    dpi=self.settings.flyer_dpi,
                    bands_per_page=self.settings.flyer_bands_per_page,
                    overlap_ratio=self.settings.flyer_overlap_ratio,
                    max_width_px=self.settings.flyer_max_band_width_px,
                    image_format=self.settings.flyer_image_format,
                    jpeg_quality=self.settings.flyer_jpeg_quality,
                )
                slice_seconds = monotonic() - slice_started
                page_count = log_campaign_pdf_ready(
                    logger,
                    campaign_key=item.campaign_key,
                    sha256=sha256,
                    size_bytes=size_bytes,
                    pdf_cached=pdf_cached,
                    bands=bands,
                    dpi=self.settings.flyer_dpi,
                    image_format=self.settings.flyer_image_format,
                    download_seconds=download_seconds,
                    slice_seconds=slice_seconds,
                )
                band_summaries: list[BandExtractionSummary] = []
                # Invoke the vision model (Gemini) only for uncached or failed bands;
                # previously succeeded bands are reused from `scrape_extractions`.
                band_results = await extract_flyer_bands_with_cache(
                    bands,
                    extractor=extractor,
                    extraction_repo=extraction_repo,
                    scrape_run_id=self._scrape_run_id,
                    supermarket_id=self._supermarket_id,
                    payload_sha256=sha256,
                    source_url=item.pdf_url,
                    file_path=str(pdf_path),
                    file_size_bytes=size_bytes,
                    campaign_key=item.campaign_key,
                    campaign_title=item.title,
                    html_valid_until=item.html_valid_until,
                    # Commit after each band so subsequent runs resume only failed/missing bands.
                    on_band_persisted=self._conn.commit if self._conn is not None else None,
                    on_summary=band_summaries.append,
                )
                bbox_present, bbox_rejected = count_bbox_telemetry(band_results)
                telemetry.bbox_present += bbox_present
                telemetry.bbox_rejected += bbox_rejected
                merged = merge_band_extractions(
                    band_results,
                    html_valid_until=item.html_valid_until,
                    known_store_numbers=self.settings.jauserve_store_numbers,
                    confidence_threshold=self.settings.flyer_confidence_threshold,
                )
                offer_pairs = merged_items_to_raw_offer_pairs(
                    merged,
                    listing_item=item,
                    sao_carlos_stores=self.settings.jauserve_store_numbers,
                )
                offers = [offer for _, offer in offer_pairs]
                summary = build_campaign_summary(
                    campaign_key=item.campaign_key,
                    title=item.title,
                    pdf_sha256=sha256,
                    pdf_size_bytes=size_bytes,
                    pdf_cached=pdf_cached,
                    page_count=page_count,
                    band_summary=band_summaries[0],
                    merged_items=merged,
                    offers=offers,
                    elapsed_seconds=monotonic() - campaign_started,
                )
                log_campaign_summary(logger, summary)
                telemetry.campaigns.append(summary)
                all_offers.extend(offers)
                for merged_item, _ in offer_pairs:
                    crop_contexts.append((pdf_path, sha256, merged_item))

            removed_pdfs = cleanup_expired_flyers(
                self.settings.flyer_storage_dir,
                self.settings.flyer_retention_days,
                supermarket_slug=self.supermarket_slug,
            )
            telemetry.expired_pdfs_removed = removed_pdfs
            if removed_pdfs:
                logger.info("Removed %d expired flyer PDF(s) from cache", removed_pdfs)
            if self._conn is not None and self._supermarket_id is not None and all_offers:
                known_brands = load_known_brands(self._conn, self._supermarket_id)
                all_offers, brands_recovered = recover_missing_brands(all_offers, known_brands)
                if brands_recovered:
                    logger.info(
                        "Recovered missing brand for %d/%d physical offer(s)",
                        brands_recovered,
                        len(all_offers),
                    )
                catalog = load_online_catalog_metadata(self._conn, self._supermarket_id)
                enriched_offers = enrich_offers_from_online_catalog(all_offers, catalog)
                matched, ean_added, image_added = compute_enrichment_counts(
                    all_offers,
                    enriched_offers,
                )
                telemetry.enriched_offers = matched
                telemetry.enriched_ean = ean_added
                telemetry.enriched_image_url = image_added
                logger.info(
                    "Enriched physical offers from online catalog: %d/%d matched "
                    "(ean=%d, image_url=%d)",
                    matched,
                    len(all_offers),
                    ean_added,
                    image_added,
                )
                all_offers = enriched_offers

            if self.settings.jauserve_flyer_crops_enabled and all_offers:
                media_prefix = self.settings.flyer_media_url_prefix.rstrip("/")
                cropped_offers: list[RawOffer] = []
                for offer, (pdf_path, sha256, merged_item) in zip(
                    all_offers,
                    crop_contexts,
                    strict=True,
                ):
                    if offer.image_url is not None:
                        telemetry.image_crop_skipped += 1
                        cropped_offers.append(offer)
                        continue
                    if merged_item.item.image_bbox is None or merged_item.band_clip is None:
                        telemetry.image_crop_skipped += 1
                        cropped_offers.append(offer)
                        continue
                    crop_path = crop_flyer_item(
                        pdf_path=pdf_path,
                        pdf_sha256=sha256,
                        page_number=merged_item.page_number,
                        band_index=merged_item.band_index,
                        item_index=merged_item.item_index,
                        band_clip=merged_item.band_clip,
                        image_bbox=merged_item.item.image_bbox,
                        media_dir=self.settings.flyer_media_dir,
                        supermarket_slug=self.supermarket_slug,
                        jpeg_quality=self.settings.flyer_jpeg_quality,
                    )
                    if crop_path is None:
                        telemetry.image_crop_rejected += 1
                        cropped_offers.append(offer)
                        continue
                    telemetry.image_crop_added += 1
                    crop_url = f"{media_prefix}/{self.supermarket_slug}/{crop_path.name}"
                    cropped_offers.append(offer.model_copy(update={"image_url": crop_url}))
                all_offers = cropped_offers
                if telemetry.image_crop_added or telemetry.image_crop_rejected:
                    logger.info(
                        "Cropped flyer product images: added=%d skipped=%d rejected=%d",
                        telemetry.image_crop_added,
                        telemetry.image_crop_skipped,
                        telemetry.image_crop_rejected,
                    )

            populate_physical_coverage_telemetry(
                telemetry,
                all_offers,
                media_url_prefix=self.settings.flyer_media_url_prefix,
            )
            self.telemetry = telemetry
            return all_offers
        finally:
            if owns_client:
                await client.aclose()
