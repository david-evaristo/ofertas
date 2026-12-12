"""Playwright-based Super Tonin collector for the VipCommerce JSON API."""

import asyncio
import json
import logging
import random
from dataclasses import dataclass
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page, async_playwright

from app.collectors.base import (
    MISSING_ROBOTS_STATUSES,
    RobotsPolicy,
    SupermarketCollector,
    unrestricted_robots,
)
from app.collectors.registry import registry
from app.collectors.supertonin.parser import (
    build_category_paths,
    extract_paginator,
    extract_products,
    extract_total_pages,
    parse_products,
)
from app.domain.exceptions import CollectorError, ParserError, RegionNotConfiguredError
from app.domain.schemas import RawOffer

logger = logging.getLogger(__name__)

REAUTH_STATUSES = frozenset({401, 403})


@dataclass(frozen=True)
class BootstrapResult:
    """Authentication headers and first page captured from the offers site."""

    headers: dict[str, str]
    payload: object
    request_url: str


@registry.register("supertonin")
class SupertoninCollector(SupermarketCollector):
    """Collect Super Tonin offers from the VipCommerce API through a browser."""

    slug = "supertonin"

    @property
    def base_url(self) -> str:
        """Return the configured Super Tonin site root."""
        return self.settings.supertonin_base_url.rstrip("/")

    @property
    def api_base_url(self) -> str:
        """Return the configured VipCommerce API root."""
        return self.settings.supertonin_api_base_url.rstrip("/")

    @property
    def offers_url(self) -> str:
        """Return the offers page used to bootstrap the browser session."""
        return f"{self.base_url}{self.settings.supertonin_offers_path}"

    def _store_path(self, cd_id: str) -> str:
        """Build the organization/filial/store path shared by the API endpoints."""
        return (
            f"/api-admin/v1/org/{self.settings.supertonin_organization_id}"
            f"/filial/{self.settings.supertonin_filial_id}"
            f"/centro_distribuicao/{cd_id}/loja"
        )

    def offers_api_url(self, cd_id: str, page_number: int = 1) -> str:
        """Build the paginated offers endpoint URL for one distribution center."""
        return (
            f"{self.api_base_url}{self._store_path(cd_id)}/produtos/em-oferta"
            f"?page={page_number}&limit={self.settings.supertonin_page_size}"
        )

    def category_tree_url(self, cd_id: str) -> str:
        """Build the category tree endpoint URL for one distribution center."""
        return (
            f"{self.api_base_url}{self._store_path(cd_id)}"
            "/classificacoes_mercadologicas/departamentos/arvore"
        )

    @staticmethod
    def _is_offers_response(url: str) -> bool:
        """Return whether a response URL is the paginated offers endpoint."""
        return "/produtos/em-oferta" in urlparse(url).path

    async def collect(self) -> list[RawOffer]:
        """Collect every configured distribution center and return the raw offers."""
        self.complete = True
        cd_ids = self.settings.supertonin_cd_ids
        if not cd_ids:
            raise RegionNotConfiguredError("No Super Tonin distribution centers configured")

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=self.settings.scraper_headless
            )
            logger.info(
                "Browser launched (headless=%s)", self.settings.scraper_headless
            )
            try:
                context = await browser.new_context(
                    locale="pt-BR",
                    user_agent=self.settings.scraper_user_agent,
                    viewport={"width": 1366, "height": 900},
                )
                policy = await self._load_robots(context)
                self.ensure_same_site(self.offers_url)
                policy.ensure_allowed(self.offers_url)

                bootstrap_page = await context.new_page()
                bootstrap = await self._bootstrap(bootstrap_page)
                logger.info(
                    "Captured VipCommerce session headers from %s",
                    bootstrap.request_url,
                )

                api_page = await context.new_page()
                await api_page.set_extra_http_headers(bootstrap.headers)

                collected: dict[tuple[str | None, str], RawOffer] = {}
                for index, cd_id in enumerate(cd_ids):
                    first_payload = None
                    marker = f"/centro_distribuicao/{cd_id}/"
                    if index == 0 and marker in bootstrap.request_url:
                        first_payload = bootstrap.payload

                    try:
                        offers = await self._collect_cd(
                            api_page,
                            bootstrap_page,
                            bootstrap.headers,
                            cd_id,
                            first_payload=first_payload,
                        )
                    except CollectorError as exc:
                        if index == 0:
                            raise
                        logger.warning(
                            "Failed to collect Super Tonin distribution center %s: %s",
                            cd_id,
                            exc,
                        )
                        self.complete = False
                        continue

                    for offer in offers:
                        key = (offer.store_region_key, offer.external_id or offer.name)
                        collected.setdefault(key, offer)

                logger.info(
                    "Finished Super Tonin collection: %d unique offers from %d "
                    "distribution center(s)",
                    len(collected),
                    len(cd_ids),
                )
                return list(collected.values())
            finally:
                await browser.close()

    async def _load_robots(self, context: BrowserContext) -> RobotsPolicy:
        """Fetch and parse `robots.txt`, allowing access when it is absent."""
        url = self.robots_url
        logger.info("Fetching robots.txt from %s", url)
        try:
            response = await context.request.get(
                url, timeout=self.settings.scraper_timeout_ms
            )
        except Exception as exc:  # noqa: BLE001 - surface any transport failure uniformly
            raise CollectorError(f"Could not fetch robots.txt from {url!r}") from exc

        if response.status in MISSING_ROBOTS_STATUSES:
            return unrestricted_robots(self.user_agent)
        if not response.ok:
            raise CollectorError(
                f"Could not fetch robots.txt from {url!r}: HTTP {response.status}"
            )

        policy = RobotsPolicy(await response.text(), self.user_agent)
        logger.info("robots.txt loaded; offers page will be validated before navigation")
        return policy

    async def _bootstrap(self, page: Page) -> BootstrapResult:
        """Load `/ofertas` and capture the authenticated offers request it emits."""
        try:
            async with page.expect_response(
                lambda response: self._is_offers_response(response.url),
                timeout=self.settings.scraper_timeout_ms,
            ) as response_info:
                await page.goto(
                    self.offers_url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.scraper_timeout_ms,
                )
            response = await response_info.value
        except Exception as exc:  # noqa: BLE001 - any failure means no session headers
            raise CollectorError(
                "Could not capture the Super Tonin offers request from the offers page"
            ) from exc

        if response.status >= 400:
            raise CollectorError(
                "Super Tonin offers request failed with "
                f"HTTP {response.status} during bootstrap"
            )

        try:
            payload = await response.json()
        except Exception as exc:  # noqa: BLE001 - invalid JSON means no usable session
            raise CollectorError(
                "Super Tonin offers bootstrap returned an invalid JSON payload"
            ) from exc

        headers = dict(response.request.headers)
        if not headers:
            raise CollectorError("Super Tonin bootstrap returned no request headers")

        return BootstrapResult(
            headers=headers,
            payload=payload,
            request_url=response.url,
        )

    async def _collect_cd(
        self,
        page: Page,
        bootstrap_page: Page,
        headers: dict[str, str],
        cd_id: str,
        *,
        first_payload: object | None = None,
    ) -> list[RawOffer]:
        """Collect one distribution center, paginating until the last page."""
        store_region_key = f"cd-{cd_id}"
        category_paths = await self._load_category_paths(
            page, bootstrap_page, headers, cd_id
        )

        if first_payload is None:
            payload, headers = await self._fetch_json(
                page,
                self.offers_api_url(cd_id, 1),
                headers,
                bootstrap_page=bootstrap_page,
            )
        else:
            payload = first_payload

        total_pages = extract_total_pages(payload)
        max_pages = self.settings.supertonin_max_pages
        pages_to_fetch = min(total_pages, max_pages) if total_pages else 1
        paginator = extract_paginator(payload)
        total_items = paginator.get("total_items")

        collected: dict[str, RawOffer] = {}
        started = asyncio.get_running_loop().time()
        self._merge_page(
            collected,
            payload,
            cd_id=cd_id,
            store_region_key=store_region_key,
            category_paths=category_paths,
            first_page=True,
        )
        logger.info(
            "Super Tonin %s page 1/%d: %d unique offers (%s total, %.2fs)",
            store_region_key,
            pages_to_fetch,
            len(collected),
            "unknown" if total_items is None else total_items,
            asyncio.get_running_loop().time() - started,
        )

        for page_number in range(2, pages_to_fetch + 1):
            await self._delay()
            page_started = asyncio.get_running_loop().time()
            try:
                payload, headers = await self._fetch_json(
                    page,
                    self.offers_api_url(cd_id, page_number),
                    headers,
                    bootstrap_page=bootstrap_page,
                )
                self._merge_page(
                    collected,
                    payload,
                    cd_id=cd_id,
                    store_region_key=store_region_key,
                    category_paths=category_paths,
                    first_page=False,
                )
            except (CollectorError, ParserError) as exc:
                logger.warning(
                    "Failed to collect %s page %d/%d: %s",
                    store_region_key,
                    page_number,
                    pages_to_fetch,
                    exc,
                )
                self.complete = False
                break

            logger.info(
                "Super Tonin %s page %d/%d: %d unique offers (%s total, %.2fs)",
                store_region_key,
                page_number,
                pages_to_fetch,
                len(collected),
                "unknown" if total_items is None else total_items,
                asyncio.get_running_loop().time() - page_started,
            )

            if not extract_products(payload):
                logger.info(
                    "Super Tonin %s page %d returned no products; stopping pagination",
                    store_region_key,
                    page_number,
                )
                break

        logger.info(
            "Finished Super Tonin %s: %d unique offers in %.2fs",
            store_region_key,
            len(collected),
            asyncio.get_running_loop().time() - started,
        )
        return list(collected.values())

    async def _load_category_paths(
        self,
        page: Page,
        bootstrap_page: Page,
        headers: dict[str, str],
        cd_id: str,
    ) -> dict[int, list[str]]:
        """Fetch the category tree once, falling back to empty paths on failure."""
        try:
            payload, _ = await self._fetch_json(
                page,
                self.category_tree_url(cd_id),
                headers,
                bootstrap_page=bootstrap_page,
            )
        except CollectorError as exc:
            logger.warning(
                "Could not load Super Tonin category tree for cd-%s: %s", cd_id, exc
            )
            return {}

        paths = build_category_paths(payload)
        logger.info(
            "Loaded %d Super Tonin category paths for cd-%s", len(paths), cd_id
        )
        return paths

    def _merge_page(
        self,
        collected: dict[str, RawOffer],
        payload: object,
        *,
        cd_id: str,
        store_region_key: str,
        category_paths: dict[int, list[str]],
        first_page: bool,
    ) -> None:
        """Parse one payload page and merge its offers into the collection."""
        try:
            offers = parse_products(
                payload,
                category_paths=category_paths,
                store_region_key=store_region_key,
                base_url=self.base_url,
            )
        except ParserError as exc:
            if first_page:
                raise CollectorError(
                    f"Could not parse Super Tonin offers for cd-{cd_id}"
                ) from exc
            raise

        for offer in offers:
            key = offer.external_id or offer.name
            collected.setdefault(key, offer)

    async def _fetch_json(
        self,
        page: Page,
        url: str,
        headers: dict[str, str],
        *,
        bootstrap_page: Page | None = None,
    ) -> tuple[object, dict[str, str]]:
        """Navigate to an API URL and parse its JSON body, re-authenticating once."""
        for attempt in (1, 2):
            try:
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.scraper_timeout_ms,
                )
            except Exception as exc:  # noqa: BLE001 - report the failing URL uniformly
                raise CollectorError(f"Failed to load {url!r}: {exc}") from exc

            status = getattr(response, "status", 200)
            if status in REAUTH_STATUSES and bootstrap_page is not None and attempt == 1:
                logger.info(
                    "Super Tonin returned HTTP %d; recapturing session headers",
                    status,
                )
                bootstrap = await self._bootstrap(bootstrap_page)
                headers = dict(bootstrap.headers)
                await page.set_extra_http_headers(headers)
                continue

            if status >= 400:
                raise CollectorError(f"Super Tonin API returned HTTP {status} for {url!r}")

            try:
                text = await page.inner_text("body")
                payload = json.loads(text)
            except Exception as exc:  # noqa: BLE001 - invalid JSON is a collector error
                raise CollectorError(
                    f"Super Tonin API returned invalid JSON for {url!r}"
                ) from exc

            return payload, headers

        raise CollectorError(f"Super Tonin authentication failed for {url!r}")

    async def _delay(self) -> None:
        """Wait a random delay between page requests."""
        delay = random.uniform(
            self.settings.scraper_min_delay_seconds,
            self.settings.scraper_max_delay_seconds,
        )
        logger.debug("Waiting %.2fs before the next Super Tonin page", delay)
        await asyncio.sleep(delay)
