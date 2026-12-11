"""Playwright-based Savegnago collector with passive GraphQL interception."""

import asyncio
import logging
import random
from typing import ClassVar
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page, Response, async_playwright

from app.collectors.base import RobotsPolicy, SupermarketCollector
from app.collectors.registry import registry
from app.collectors.savegnago.parser import parse_products
from app.domain.exceptions import CollectorError, ParserError, RegionNotConfiguredError
from app.domain.schemas import RawOffer

logger = logging.getLogger(__name__)


@registry.register("savegnago")
class SavegnagoCollector(SupermarketCollector):
    """Collect Savegnago offers by reading the GraphQL responses the site emits."""

    slug = "savegnago"

    OFFER_PATHS: ClassVar[tuple[str, ...]] = (
        "/promocoes",
        "/ofertas-da-semana",
        "/descontos-save-ganhe",
        "/ofertas-exclusivas-online",
    )
    SCROLL_STEPS: ClassVar[int] = 8
    SCROLL_DELTA_PX: ClassVar[int] = 2500

    @property
    def base_url(self) -> str:
        """Return the configured Savegnago site root."""
        return self.settings.savegnago_base_url.rstrip("/")

    async def collect(self) -> list[RawOffer]:
        """Navigate the allowed offer pages and return the intercepted offers."""
        state_path = self.settings.savegnago_storage_state
        if not state_path.exists():
            raise RegionNotConfiguredError(
                f"Missing Savegnago session state file: {state_path}"
            )

        logger.info("Loaded Savegnago session state from %s", state_path)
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
                    storage_state=str(state_path),
                    viewport={"width": 1366, "height": 900},
                )
                policy = await self._load_robots(context)
                page = await context.new_page()
                return await self._collect_pages(page, policy)
            finally:
                await browser.close()

    async def _load_robots(self, context: BrowserContext) -> RobotsPolicy:
        """Fetch and parse the site's `robots.txt` before any navigation."""
        url = self.robots_url
        logger.info("Fetching robots.txt from %s", url)
        try:
            response = await context.request.get(
                url, timeout=self.settings.scraper_timeout_ms
            )
        except Exception as exc:  # noqa: BLE001 - surface any transport failure uniformly
            raise CollectorError(f"Could not fetch robots.txt from {url!r}") from exc

        if not response.ok:
            raise CollectorError(
                f"Could not fetch robots.txt from {url!r}: HTTP {response.status}"
            )
        policy = RobotsPolicy(await response.text(), self.user_agent)
        logger.info("robots.txt loaded; offer pages will be validated before navigation")
        return policy

    async def _collect_pages(
        self, page: Page, policy: RobotsPolicy
    ) -> list[RawOffer]:
        """Visit every allowed offer page and merge the intercepted products."""
        collected: dict[str, RawOffer] = {}
        failures: list[Exception] = []
        tasks: set[asyncio.Task[None]] = set()

        def on_response(response: Response) -> None:
            """Schedule parsing of product GraphQL responses."""
            if not self._is_products_response(response.url):
                return
            source_url = page.url
            task = asyncio.create_task(
                self._handle_response(response, source_url, collected)
            )
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        page.on("response", on_response)
        try:
            total = len(self.OFFER_PATHS)
            for index, path in enumerate(self.OFFER_PATHS, start=1):
                url = f"{self.base_url}{path}"
                self.ensure_same_site(url)
                policy.ensure_allowed(url)
                logger.info("Visiting offer page %d/%d: %s", index, total, url)
                try:
                    await page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=self.settings.scraper_timeout_ms,
                    )
                except Exception as exc:  # noqa: BLE001 - try the remaining pages
                    logger.warning("Failed to load %s: %s", url, exc)
                    failures.append(exc)
                    continue
                logger.info(
                    "Loaded offer page %d/%d; unique offers so far: %d",
                    index,
                    total,
                    len(collected),
                )
                await self._scroll(page)
        finally:
            page.remove_listener("response", on_response)

        while tasks:
            await asyncio.gather(*list(tasks), return_exceptions=True)

        if not collected and failures:
            raise CollectorError(
                f"Failed to collect from all Savegnago pages: {failures[0]}"
            ) from failures[0]

        logger.info(
            "Finished Savegnago navigation: %d unique offers from %d pages",
            len(collected),
            len(self.OFFER_PATHS),
        )
        return list(collected.values())

    async def _handle_response(
        self,
        response: Response,
        source_url: str,
        collected: dict[str, RawOffer],
    ) -> None:
        """Parse an intercepted GraphQL response into the collected mapping."""
        try:
            payload = await response.json()
        except Exception:  # noqa: BLE001 - non-JSON responses are irrelevant
            logger.debug("Ignoring non-JSON response from %s", response.url)
            return

        try:
            offers = parse_products(
                payload,
                supermarket_slug=self.slug,
                store_region_key=self.settings.savegnago_cep,
                source_url=source_url,
            )
        except ParserError as exc:
            logger.warning("Could not parse response from %s: %s", response.url, exc)
            return

        logger.debug("Intercepted %d products from %s", len(offers), response.url)
        for offer in offers:
            key = offer.external_id or f"{offer.name}|{offer.unit or ''}"
            collected[key] = offer

    async def _scroll(self, page: Page) -> None:
        """Scroll the page to trigger lazy loading of additional products."""
        for step in range(1, self.SCROLL_STEPS + 1):
            await page.mouse.wheel(0, self.SCROLL_DELTA_PX)
            delay = random.uniform(
                self.settings.scraper_min_delay_seconds,
                self.settings.scraper_max_delay_seconds,
            )
            logger.debug(
                "Scrolled step %d/%d; waiting %.2fs",
                step,
                self.SCROLL_STEPS,
                delay,
            )
            await asyncio.sleep(delay)

    def _is_products_response(self, url: str) -> bool:
        """Return whether a response URL is a VTEX `Products` GraphQL request."""
        if urlparse(url).netloc != urlparse(self.base_url).netloc:
            return False
        return "operationName=Products" in url
