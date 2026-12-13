"""Collector for Jaú Serve physical store flyers in São Carlos/SP."""

import hashlib
import logging
import sqlite3
from urllib.parse import urlparse

import httpx

from app.collectors.base import (
    MISSING_ROBOTS_STATUSES,
    RobotsPolicy,
    SupermarketCollector,
    unrestricted_robots,
)
from app.collectors.jauserve.flyer_parser import (
    cleanup_expired_flyers,
    filter_enabled_campaigns,
    merged_items_to_raw_offers,
    parse_flyer_listing_html,
    save_flyer_pdf,
)
from app.collectors.registry import registry
from app.config import Settings
from app.domain.exceptions import CollectorError
from app.domain.schemas import RawExtraction, RawOffer
from app.persistence.repositories import ScrapeExtractionRepository
from app.processing.flyer_extractor import (
    FlyerVisionExtractor,
    GeminiFlyerExtractor,
    extract_flyer_bands_with_cache,
    merge_band_extractions,
)
from app.processing.pdf_slicer import slice_pdf_to_bands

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
            logger.info(
                "Discovered %d flyer(s) at %s; processing %d campaign(s)",
                len(discovered),
                listing_url,
                len(selected),
            )

            extractor = self._get_vision_extractor()
            extraction_repo = (
                ScrapeExtractionRepository(self._conn) if self._conn is not None else None
            )
            all_offers: list[RawOffer] = []

            for item in selected:
                self.ensure_same_site(item.pdf_url)
                robots.ensure_allowed(item.pdf_url)

                pdf_resp = await client.get(item.pdf_url)
                if pdf_resp.status_code >= 400:
                    raise CollectorError(
                        f"Failed to download flyer PDF ({pdf_resp.status_code}): {item.pdf_url}"
                    )

                sha256, pdf_path, size_bytes = save_flyer_pdf(
                    pdf_resp.content,
                    self.settings.flyer_storage_dir,
                    supermarket_slug=self.supermarket_slug,
                )
                # Slice into overlapping horizontal bands because flyer PDFs are rasterized
                # full-page images; overlap prevents items near band edges from being cut off.
                bands = slice_pdf_to_bands(
                    pdf_path,
                    dpi=self.settings.flyer_dpi,
                    bands_per_page=self.settings.flyer_bands_per_page,
                    overlap_ratio=self.settings.flyer_overlap_ratio,
                    max_width_px=self.settings.flyer_max_band_width_px,
                    image_format=self.settings.flyer_image_format,
                    jpeg_quality=self.settings.flyer_jpeg_quality,
                )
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
                )
                merged = merge_band_extractions(
                    band_results,
                    html_valid_until=item.html_valid_until,
                    known_store_numbers=self.settings.jauserve_store_numbers,
                    confidence_threshold=self.settings.flyer_confidence_threshold,
                )
                offers = merged_items_to_raw_offers(
                    merged,
                    listing_item=item,
                    sao_carlos_stores=self.settings.jauserve_store_numbers,
                )
                all_offers.extend(offers)

            cleanup_expired_flyers(
                self.settings.flyer_storage_dir,
                self.settings.flyer_retention_days,
                supermarket_slug=self.supermarket_slug,
            )
            return all_offers
        finally:
            if owns_client:
                await client.aclose()
