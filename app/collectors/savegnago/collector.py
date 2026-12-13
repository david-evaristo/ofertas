"""Playwright-based Savegnago collector with passive GraphQL interception."""

import asyncio
import logging
import random
from dataclasses import dataclass
from typing import ClassVar
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse, urlunparse

from playwright.async_api import BrowserContext, Page, Response, Route, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.collectors.base import RobotsPolicy, SupermarketCollector
from app.collectors.registry import registry
from app.collectors.savegnago.parser import parse_products
from app.domain.exceptions import CollectorError, ParserError, RegionNotConfiguredError
from app.domain.schemas import RawOffer

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResponseStats:
    """Raw product counts extracted from one intercepted GraphQL response."""

    raw_count: int
    records_filtered: int | None


def count_response_products(payload: object) -> tuple[int, int | None]:
    """Return the raw product count and `recordsFiltered` from a VTEX payload."""
    if not isinstance(payload, dict):
        return 0, None

    body = payload.get("body") if isinstance(payload.get("body"), dict) else payload
    data = body.get("data")
    if not isinstance(data, dict):
        return 0, None

    containers: list[dict[str, object]] = [data]
    product_search = data.get("productSearch")
    if isinstance(product_search, dict):
        containers.insert(0, product_search)

    for container in containers:
        products = container.get("products")
        if isinstance(products, list):
            records_filtered = container.get("recordsFiltered")
            return len(products), (
                records_filtered if isinstance(records_filtered, int) else None
            )
    return 0, None


def build_page_url(url: str, page_number: int) -> str:
    """Return `url` with `page=<page_number>`, preserving existing query params."""
    parsed = urlparse(url)
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key != "page"
    ]
    query_pairs.append(("page", str(page_number)))
    return urlunparse(parsed._replace(query=urlencode(query_pairs)))


def extract_cluster_urls(
    hrefs: list[str],
    *,
    base_url: str,
    policy: RobotsPolicy,
) -> list[str]:
    """Normalize, validate, and deduplicate cluster listing URLs from raw hrefs."""
    normalized_base = f"{base_url.rstrip('/')}/"
    expected_host = urlparse(base_url).netloc
    urls: list[str] = []
    seen: set[str] = set()

    for raw_href in hrefs:
        href = raw_href.strip()
        if not href or href.startswith("#"):
            continue
        candidate = urljoin(normalized_base, href)
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or parsed.netloc != expected_host:
            logger.debug("Skipping external or non-HTTP cluster link: %s", candidate)
            continue
        if "productClusterIds" not in parsed.query:
            continue
        if candidate in seen:
            continue
        if not policy.can_fetch(candidate):
            logger.warning("Skipping cluster URL disallowed by robots.txt: %s", candidate)
            continue
        seen.add(candidate)
        urls.append(candidate)

    return urls


@registry.register("savegnago")
class SavegnagoCollector(SupermarketCollector):
    """Collect Savegnago offers by reading the GraphQL responses the site emits."""

    slug = "savegnago"

    SHOWCASE_PATH: ClassVar[str] = "/promocoes"
    LISTING_PATHS: ClassVar[tuple[str, ...]] = (
        "/ofertas-da-semana",
        "/descontos-save-ganhe",
        "/ofertas-exclusivas-online",
    )
    OFFER_PATHS: ClassVar[tuple[str, ...]] = (
        SHOWCASE_PATH,
        *LISTING_PATHS,
    )
    PRODUCTS_OPERATION_NAMES: ClassVar[tuple[str, ...]] = (
        "Products",
        "productSearchV3",
    )
    EXTRACT_CLUSTER_LINKS_SCRIPT: ClassVar[str] = """
    () => Array.from(document.querySelectorAll('a[href*="productClusterIds"]'))
        .map((anchor) => anchor.getAttribute('href') || '')
        .filter((href) => href.length > 0)
    """
    SCROLL_STEPS: ClassVar[int] = 3
    FALLBACK_SCROLL_STEPS: ClassVar[int] = 2
    SCROLL_DELTA_PX: ClassVar[int] = 2500
    NUDGE_DELAY_SECONDS: ClassVar[float] = 0.5
    RETRY_DELAYS_SECONDS: ClassVar[tuple[float, ...]] = (3.0, 8.0)

    @property
    def base_url(self) -> str:
        """Return the configured Savegnago site root."""
        return self.settings.savegnago_base_url.rstrip("/")

    async def collect(self) -> list[RawOffer]:
        """Navigate the allowed offer pages and return the intercepted offers."""
        self.complete = True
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
                if self.settings.savegnago_block_assets:
                    await context.route("**/*", self._block_heavy_assets)
                    logger.info("Blocking heavy image, media, and font requests")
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

    async def _block_heavy_assets(self, route: Route) -> None:
        """Abort heavy asset requests while allowing the page and its data."""
        if route.request.resource_type in {"image", "media", "font"}:
            await route.abort()
        else:
            await route.continue_()

    async def _collect_pages(
        self, page: Page, policy: RobotsPolicy
    ) -> list[RawOffer]:
        """Visit the showcase and paginate all allowed offer listings."""
        collected: dict[str, RawOffer] = {}
        failures: list[Exception] = []
        tasks: set[asyncio.Task[ResponseStats | None]] = set()
        response_count = 0
        started = asyncio.get_running_loop().time()

        def on_response(response: Response) -> None:
            """Schedule parsing of product GraphQL responses."""
            if not self._is_products_response(response.url):
                return
            nonlocal response_count
            response_count += 1
            source_url = page.url
            task = asyncio.create_task(
                self._handle_response(response, source_url, collected)
            )
            tasks.add(task)

        page.on("response", on_response)
        try:
            discovered_clusters = await self._visit_showcase(
                page, policy, collected, tasks, failures
            )
            listing_urls = self._build_listing_queue(discovered_clusters)
            total_listings = len(listing_urls)

            for index, listing_url in enumerate(listing_urls, start=1):
                listing_started = asyncio.get_running_loop().time()
                before = len(collected)
                logger.info(
                    "Paginating listing %d/%d: %s",
                    index,
                    total_listings,
                    listing_url,
                )
                await self._paginate_listing(
                    page, listing_url, policy, collected, tasks, failures
                )
                logger.info(
                    "Listing %d/%d finished: +%d offers (total=%d elapsed=%.2fs)",
                    index,
                    total_listings,
                    len(collected) - before,
                    len(collected),
                    asyncio.get_running_loop().time() - listing_started,
                )
        finally:
            page.remove_listener("response", on_response)
            await self._drain_tasks(tasks)

        if not collected and failures:
            raise CollectorError(
                f"Failed to collect from all Savegnago pages: {failures[0]}"
            ) from failures[0]

        logger.info(
            "Finished Savegnago navigation: %d unique offers collected "
            "(%d GraphQL responses, %.2fs)",
            len(collected),
            response_count,
            asyncio.get_running_loop().time() - started,
        )
        return list(collected.values())

    def _build_listing_queue(self, discovered_clusters: list[str]) -> list[str]:
        """Return deduplicated listing URLs preserving fixed routes then clusters."""
        queue: list[str] = []
        seen: set[str] = set()
        for url in [f"{self.base_url}{path}" for path in self.LISTING_PATHS] + discovered_clusters:
            if url not in seen:
                seen.add(url)
                queue.append(url)
        return queue

    async def _visit_showcase(
        self,
        page: Page,
        policy: RobotsPolicy,
        collected: dict[str, RawOffer],
        tasks: set[asyncio.Task[ResponseStats | None]],
        failures: list[Exception],
    ) -> list[str]:
        """Visit `/promocoes`, capture carousel products, and extract cluster URLs."""
        if not self.settings.savegnago_visit_showcase:
            logger.info(
                "Showcase visit disabled; relying on fixed listing paths: %s",
                ", ".join(self.LISTING_PATHS),
            )
            return []

        showcase_url = f"{self.base_url}{self.SHOWCASE_PATH}"
        self.ensure_same_site(showcase_url)
        if not policy.can_fetch(showcase_url):
            logger.warning("Skipping showcase disallowed by robots.txt: %s", showcase_url)
            return []

        logger.info("Visiting showcase page: %s", showcase_url)
        try:
            await self._goto_with_retry(page, showcase_url)
        except Exception as exc:  # noqa: BLE001 - continue with fixed listings
            logger.warning("Failed to load showcase %s: %s", showcase_url, exc)
            failures.append(exc)
            self.complete = False
            return []

        await self._scroll(page)
        await self._drain_tasks(tasks)
        logger.info(
            "Loaded showcase %s; unique offers so far: %d",
            showcase_url,
            len(collected),
        )

        try:
            raw_hrefs = await page.evaluate(self.EXTRACT_CLUSTER_LINKS_SCRIPT)
        except Exception as exc:  # noqa: BLE001 - cluster discovery is best-effort
            logger.warning("Failed to extract cluster links from %s: %s", showcase_url, exc)
            return []

        if not isinstance(raw_hrefs, list):
            return []

        cluster_urls = extract_cluster_urls(
            [str(href) for href in raw_hrefs],
            base_url=self.base_url,
            policy=policy,
        )
        logger.info(
            "Discovered %d allowed cluster URLs from %s",
            len(cluster_urls),
            showcase_url,
        )
        return cluster_urls

    async def _paginate_listing(
        self,
        page: Page,
        listing_url: str,
        policy: RobotsPolicy,
        collected: dict[str, RawOffer],
        tasks: set[asyncio.Task[ResponseStats | None]],
        failures: list[Exception],
    ) -> None:
        """Paginate a listing until the last page or max pages is reached."""
        max_pages = self.settings.savegnago_max_pages
        page_size = self.settings.savegnago_page_size
        raw_total = 0
        records_filtered: int | None = None

        for page_number in range(1, max_pages + 1):
            page_url = (
                listing_url
                if page_number == 1
                else build_page_url(listing_url, page_number)
            )
            self.ensure_same_site(page_url)
            if not policy.can_fetch(page_url):
                logger.warning("Skipping page disallowed by robots.txt: %s", page_url)
                break

            before_count = len(collected)
            try:
                await self._load_listing_page(page, page_url)
            except Exception as exc:  # noqa: BLE001 - stop this listing, keep others
                logger.warning("Failed to load %s: %s", page_url, exc)
                if page_number == 1:
                    failures.append(exc)
                self.complete = False
                break

            stats = await self._drain_tasks(tasks)

            page_raw = sum(item.raw_count for item in stats)
            raw_total += page_raw
            for item in stats:
                if item.records_filtered is not None:
                    records_filtered = item.records_filtered

            new_items = len(collected) - before_count
            logger.info(
                "Listing %s page %d/%d: raw=%d new=%d (total raw=%d new=%d)",
                listing_url,
                page_number,
                max_pages,
                page_raw,
                new_items,
                raw_total,
                len(collected),
            )

            if page_raw < page_size:
                if page_number == 1 and page_raw == 0:
                    logger.warning(
                        "Listing %s returned 0 products on page 1; route may be empty or retired",
                        listing_url,
                    )
                logger.info(
                    "Page %d of %s returned %d/%d raw products; stopping pagination",
                    page_number,
                    listing_url,
                    page_raw,
                    page_size,
                )
                break

            if records_filtered is not None and raw_total >= records_filtered:
                logger.info(
                    "Reached recordsFiltered=%d on %s; stopping pagination",
                    records_filtered,
                    listing_url,
                )
                break

            if page_number < max_pages:
                await asyncio.sleep(self._random_delay())

        if records_filtered is not None and raw_total != records_filtered:
            logger.warning(
                "Listing %s returned %d raw products, diverging from recordsFiltered=%d",
                listing_url,
                raw_total,
                records_filtered,
            )

    async def _load_listing_page(self, page: Page, url: str) -> None:
        """Navigate to a listing page while waiting for its product response.

        When no product response arrives within the configured timeout, a short
        scroll fallback runs to trigger lazy loading. An empty listing simply
        yields no response and is reported as such by the caller.
        """
        try:
            async with page.expect_response(
                lambda response: self._is_products_response(response.url),
                timeout=self.settings.savegnago_response_timeout_ms,
            ) as response_info:
                await self._goto_with_retry(page, url)
                await page.mouse.wheel(0, self.SCROLL_DELTA_PX)
                await asyncio.sleep(self.NUDGE_DELAY_SECONDS)
            await response_info.value
        except PlaywrightTimeoutError:
            logger.info(
                "No product response for %s within %dms; scrolling as fallback",
                url,
                self.settings.savegnago_response_timeout_ms,
            )
            steps = min(self.FALLBACK_SCROLL_STEPS, self.SCROLL_STEPS)
            await self._scroll(page, steps=steps)

    async def _goto_with_retry(self, page: Page, url: str) -> None:
        """Navigate to `url`, retrying transient failures with backoff."""
        total_attempts = len(self.RETRY_DELAYS_SECONDS) + 1
        for attempt in range(1, total_attempts + 1):
            try:
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.scraper_timeout_ms,
                )
                return
            except Exception as exc:  # noqa: BLE001 - retried below, re-raised last
                if attempt >= total_attempts:
                    raise
                delay = self.RETRY_DELAYS_SECONDS[attempt - 1]
                logger.warning(
                    "Failed to load %s (attempt %d/%d): %s; retrying in %.1fs",
                    url,
                    attempt,
                    total_attempts,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

    async def _drain_tasks(self, tasks: set[asyncio.Task[object]]) -> list[ResponseStats]:
        """Wait for all pending GraphQL response parsing tasks to finish."""
        stats: list[ResponseStats] = []
        while tasks:
            batch = list(tasks)
            results = await asyncio.gather(*batch, return_exceptions=True)
            for task in batch:
                tasks.discard(task)
            for result in results:
                if isinstance(result, ResponseStats):
                    stats.append(result)
        return stats

    def _random_delay(self) -> float:
        """Return a randomized polite delay within the configured bounds."""
        return random.uniform(
            self.settings.scraper_min_delay_seconds,
            self.settings.scraper_max_delay_seconds,
        )

    async def _handle_response(
        self,
        response: Response,
        source_url: str,
        collected: dict[str, RawOffer],
    ) -> ResponseStats | None:
        """Parse an intercepted GraphQL response into the collected mapping."""
        try:
            payload = await response.json()
        except Exception:  # noqa: BLE001 - non-JSON responses are irrelevant
            logger.debug("Ignoring non-JSON response from %s", response.url)
            return None

        raw_count, records_filtered = count_response_products(payload)
        stats = ResponseStats(raw_count=raw_count, records_filtered=records_filtered)

        try:
            offers = parse_products(
                payload,
                supermarket_slug=self.slug,
                store_region_key=self.settings.savegnago_cep,
                source_url=source_url,
            )
        except ParserError as exc:
            logger.warning("Could not parse response from %s: %s", response.url, exc)
            return stats

        logger.debug("Intercepted %d products from %s", len(offers), response.url)
        for offer in offers:
            key = offer.external_id or f"{offer.name}|{offer.unit or ''}"
            collected[key] = offer
        return stats

    async def _scroll(self, page: Page, *, steps: int | None = None) -> None:
        """Scroll the page to trigger lazy loading of additional products.

        Stops early when the page reaches the bottom and its height stops
        growing, avoiding unnecessary waits on short pages. `steps` overrides
        the configured scroll count for fallback use.
        """
        total_steps = self.SCROLL_STEPS if steps is None else steps
        stable_rounds = 0
        last_height = 0
        for step in range(1, total_steps + 1):
            height = await page.evaluate(
                "() => Math.max(document.body?.scrollHeight || 0, "
                "document.documentElement?.scrollHeight || 0)"
            )
            if height == last_height:
                stable_rounds += 1
            else:
                stable_rounds = 0
            last_height = height

            at_bottom = await page.evaluate(
                "() => (window.scrollY + window.innerHeight) >= "
                "(Math.max(document.body?.scrollHeight || 0, "
                "document.documentElement?.scrollHeight || 0) - 10)"
            )
            if at_bottom and stable_rounds >= 1 and step > 1:
                logger.debug(
                    "Stopping scroll early at step %d/%d (page height stable at bottom)",
                    step,
                    total_steps,
                )
                break

            await page.mouse.wheel(0, self.SCROLL_DELTA_PX)
            delay = self._random_delay()
            logger.debug(
                "Scrolled step %d/%d; waiting %.2fs",
                step,
                total_steps,
                delay,
            )
            await asyncio.sleep(delay)

    def _is_products_response(self, url: str) -> bool:
        """Return whether a response URL is a supported VTEX product GraphQL request."""
        parsed = urlparse(url)
        if parsed.netloc != urlparse(self.base_url).netloc:
            return False
        operations = parse_qs(parsed.query).get("operationName", [])
        return any(op in self.PRODUCTS_OPERATION_NAMES for op in operations)
