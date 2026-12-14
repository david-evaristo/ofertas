"""Playwright-based Jaú Serve collector for the São Carlos store regions."""

import asyncio
import logging
import random
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from playwright.async_api import (
    BrowserContext,
    Page,
    Route,
    async_playwright,
)
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.collectors.base import (
    MISSING_ROBOTS_STATUSES,
    RobotsPolicy,
    SupermarketCollector,
    unrestricted_robots,
)
from app.collectors.jauserve.parser import DEFAULT_CATEGORY_PATH, parse_tiles
from app.collectors.registry import registry
from app.domain.exceptions import CollectorError, RegionNotConfiguredError
from app.domain.schemas import RawOffer

logger = logging.getLogger(__name__)


@registry.register("jauserve")
class JauServeCollector(SupermarketCollector):
    """Collect Jaú Serve offers from the server-rendered promotion category."""

    slug = "jauserve"

    SITE_PATH_PREFIX: ClassVar[str] = "/on/demandware.store/Sites-JauServe-Site/pt_BR"
    CATEGORY_ID: ClassVar[str] = "Rotina"
    MAX_PAGES: ClassVar[int] = 200
    RETRY_DELAYS_SECONDS: ClassVar[tuple[float, ...]] = (3.0, 8.0)

    EXTRACT_SCRIPT: ClassVar[str] = """
    () => {
      const text = (root, selector) => {
        const el = root.querySelector(selector);
        return el ? (el.textContent || '').trim() : null;
      };
      const attr = (root, selector, name) => {
        const el = root.querySelector(selector);
        return el ? el.getAttribute(name) : null;
      };
      const list = (root, selector) => Array.from(root.querySelectorAll(selector))
        .map((el) => (el.textContent || '').trim())
        .filter((value) => value.length > 0);

      const tiles = Array.from(document.querySelectorAll('.grid-tile[data-pid]')).map((tile) => {
        const link = tile.querySelector('a.link.txt-ellipsis') || tile.querySelector('a.link');
        const image = tile.querySelector('img.tile-image') || tile.querySelector('img');
        const itemRoot = tile.querySelector('[data-itemid]') || tile;
        return {
          pid: tile.getAttribute('data-pid'),
          item_id: itemRoot.getAttribute('data-itemid'),
          name: link ? (link.textContent || '').trim() : null,
          href: link ? link.getAttribute('href') : null,
          image_url: image
            ? (image.getAttribute('src') || image.getAttribute('data-src'))
            : null,
          current_price: attr(tile, '.sales .value', 'content') || text(tile, '.sales .value'),
          previous_price: attr(tile, '.strike-through.list .value', 'content')
            || text(tile, '.strike-through.list .value'),
          promo_tags: list(tile, '.promoTags-text'),
          offer_messages: list(tile, '.offerMsg'),
          offer_details: list(tile, '.offerDetails'),
          validity: text(tile, '.offerValidade'),
          observation: text(tile, '.tile__observation_price'),
        };
      });

      const bodyText = document.body ? (document.body.innerText || '') : '';
      const viewedMatch = bodyText.match(/(\\d+)\\s+de\\s+(\\d+)\\s+produtos/i);
      const totalMatch = bodyText.match(/de\\s+(\\d+)\\s+produtos/i);
      const loadMore = Array.from(document.querySelectorAll('[data-url]'))
        .map((el) => el.getAttribute('data-url'))
        .find((url) => url && url.indexOf('Search-UpdateGrid') !== -1) || null;

      return {
        tiles: tiles,
        viewed: viewedMatch ? parseInt(viewedMatch[1], 10) : null,
        total: totalMatch ? parseInt(totalMatch[1], 10) : null,
        next_url: loadMore,
      };
    }
    """

    @property
    def base_url(self) -> str:
        """Return the configured Jaú Serve site root."""
        return self.settings.jauserve_base_url.rstrip("/")

    @property
    def page_size(self) -> int:
        """Return how many products every grid fragment should request."""
        return self.settings.jauserve_page_size

    def store_selection_url(self, postcode: str) -> str:
        """Build the endpoint URL that selects a pickup store by postcode."""
        query = urlencode({"postcode": postcode})
        return f"{self.base_url}{self.SITE_PATH_PREFIX}/Delivery-SetPickupStore?{query}"

    def category_url(self, start: int = 0) -> str:
        """Build the promotion category URL for a given page offset."""
        query = urlencode(
            {"cgid": self.CATEGORY_ID, "start": start, "sz": self.page_size}
        )
        return f"{self.base_url}{self.SITE_PATH_PREFIX}/Search-Show?{query}"

    def fragment_url(self, start: int = 0) -> str:
        """Build the lighter grid-fragment URL used for the first page."""
        query = urlencode(
            {
                "cgid": self.CATEGORY_ID,
                "pmin": "0,01",
                "start": start,
                "sz": self.page_size,
            }
        )
        return f"{self.base_url}{self.SITE_PATH_PREFIX}/Search-UpdateGrid?{query}"

    async def collect(self) -> list[RawOffer]:
        """Select every configured store and return the offers found in each one."""
        postcodes = self.settings.jauserve_postcodes
        if not postcodes:
            raise RegionNotConfiguredError("No Jaú Serve store postcodes configured")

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
                if self.settings.jauserve_block_assets:
                    await context.route("**/*", self._block_heavy_assets)
                policy = await self._load_robots(context)
                page = await context.new_page()
                return await self._collect_regions(page, policy)
            finally:
                await browser.close()

    async def _collect_regions(self, page: Page, policy: RobotsPolicy) -> list[RawOffer]:
        """Collect every configured region, isolating failures per postcode."""
        postcodes = self.settings.jauserve_postcodes
        collected: dict[str, RawOffer] = {}
        completed_regions = 0
        for postcode in postcodes:
            try:
                offers = await self._collect_store(page, policy, postcode)
            except Exception as exc:  # noqa: BLE001 - isolate regional failures
                self._mark_region_incomplete(postcode)
                if completed_regions == 0:
                    raise
                logger.warning(
                    "Collection for postcode %s failed; continuing with the "
                    "remaining regions: %s",
                    postcode,
                    exc,
                )
                continue
            completed_regions += 1
            for offer in offers:
                key = f"{postcode}|{offer.external_id or offer.name}"
                collected.setdefault(key, offer)
        logger.info(
            "Collection finished for %s: postcodes=%s offers=%d incomplete_regions=%s",
            self.slug,
            ",".join(postcodes),
            len(collected),
            ",".join(sorted(self.incomplete_regions)) or "none",
        )
        return list(collected.values())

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
        logger.info("robots.txt loaded; offer pages will be validated before navigation")
        return policy

    def _mark_region_incomplete(self, postcode: str) -> None:
        """Record that a region could not be collected completely."""
        self.incomplete_regions.add(postcode)

    async def _block_heavy_assets(self, route: Route) -> None:
        """Abort heavy asset requests while allowing the page and its data."""
        if route.request.resource_type in {"image", "media", "font"}:
            await route.abort()
        else:
            await route.continue_()

    async def _select_store(
        self, context: BrowserContext, postcode: str, policy: RobotsPolicy
    ) -> None:
        """Select a pickup store so the site returns its assortment and prices."""
        url = self.store_selection_url(postcode)
        self.ensure_same_site(url)
        policy.ensure_allowed(url)
        total_attempts = len(self.RETRY_DELAYS_SECONDS) + 1
        response = None

        for attempt in range(1, total_attempts + 1):
            try:
                response = await context.request.get(
                    url, timeout=self.settings.scraper_timeout_ms
                )
            except Exception as exc:  # noqa: BLE001 - retried below, re-raised last
                if attempt >= total_attempts:
                    raise CollectorError(
                        f"Could not select store for {postcode!r}"
                    ) from exc
                delay = self.RETRY_DELAYS_SECONDS[attempt - 1]
                logger.warning(
                    "Store selection for %s failed (attempt %d/%d): %s; "
                    "retrying in %.1fs",
                    postcode,
                    attempt,
                    total_attempts,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
                continue

            if response.status >= 500 and attempt < total_attempts:
                delay = self.RETRY_DELAYS_SECONDS[attempt - 1]
                logger.warning(
                    "Store selection for %s returned HTTP %d (attempt %d/%d); "
                    "retrying in %.1fs",
                    postcode,
                    response.status,
                    attempt,
                    total_attempts,
                    delay,
                )
                await asyncio.sleep(delay)
                continue
            break

        if response is None or not response.ok:
            status = "unknown" if response is None else response.status
            raise RegionNotConfiguredError(
                f"Store selection failed for {postcode!r}: HTTP {status}"
            )

        try:
            payload = await response.json()
        except Exception as exc:  # noqa: BLE001 - invalid JSON means the store was not set
            raise RegionNotConfiguredError(
                f"Store selection returned an invalid payload for {postcode!r}"
            ) from exc

        if not isinstance(payload, dict) or payload.get("data") != "success":
            raise RegionNotConfiguredError(
                f"Store selection was not accepted for {postcode!r}"
            )

        logger.info("Selected Jau Serve store for postcode %s", postcode)

    async def _collect_store(
        self, page: Page, policy: RobotsPolicy, postcode: str
    ) -> list[RawOffer]:
        """Collect every page of the promotion category for one store region."""
        await self._select_store(page.context, postcode, policy)

        collected: dict[str, RawOffer] = {}
        url = self.fragment_url()
        visited: set[str] = set()
        seen_pids: set[str] = set()
        max_pages = self.settings.jauserve_max_pages
        started = asyncio.get_running_loop().time()
        pages_visited = 0
        tiles_raw = 0
        duplicate_pages = 0
        expected_total: int | None = None
        viewed_count: int | None = None
        stop_reason = "unknown"
        first_page_fallback_used = False

        for page_number in range(1, max_pages + 1):
            page_started = asyncio.get_running_loop().time()
            self.ensure_same_site(url)
            policy.ensure_allowed(url)
            if url in visited:
                stop_reason = "repeated_url"
                logger.warning("Stopping pagination at repeated URL %s", url)
                break
            visited.add(url)

            logger.info(
                "Visiting Jau Serve page %d/%d for postcode %s: %s",
                page_number,
                max_pages,
                postcode,
                url,
            )
            try:
                await self._goto_with_retry(page, url)
            except Exception as exc:  # noqa: BLE001 - isolate failures per page
                if page_number == 1:
                    raise CollectorError(f"Failed to load {url!r}: {exc}") from exc
                stop_reason = "page_error"
                logger.warning(
                    "Failed to load page %d for postcode %s; stopping this region: %s",
                    page_number,
                    postcode,
                    exc,
                )
                break
            pages_visited += 1
            await self._wait_for_tiles(page, expected_total, len(collected))

            data = await self._extract_page(page)
            tiles = data.get("tiles") or []
            total = data.get("total")
            viewed = data.get("viewed")
            if isinstance(total, int):
                expected_total = total
            if isinstance(viewed, int):
                viewed_count = viewed

            offers_before = len(collected)
            tiles_raw += len(tiles)
            for tile in tiles:
                pid = tile.get("pid")
                if isinstance(pid, str) and pid:
                    seen_pids.add(pid)
            offers = parse_tiles(
                tiles,
                store_region_key=postcode,
                category_path=(DEFAULT_CATEGORY_PATH,),
                base_url=self.base_url,
            )
            for offer in offers:
                key = offer.external_id or offer.name
                collected.setdefault(key, offer)
            new_items = len(collected) - offers_before
            if tiles and new_items == 0:
                duplicate_pages += 1

            logger.info(
                "Page %d/%d for postcode %s: tiles_raw=%d tiles_unique=%d "
                "new=%d total_offers=%d viewed=%s expected=%s (%.2fs)",
                page_number,
                max_pages,
                postcode,
                len(tiles),
                len(seen_pids),
                new_items,
                len(collected),
                "unknown" if viewed_count is None else viewed_count,
                "unknown" if total is None else total,
                asyncio.get_running_loop().time() - page_started,
            )

            if not tiles:
                if page_number == 1 and not first_page_fallback_used:
                    first_page_fallback_used = True
                    logger.warning(
                        "Grid fragment returned no tiles for postcode %s; "
                        "falling back to the full Search-Show page",
                        postcode,
                    )
                    url = self.category_url()
                    await self._delay()
                    continue
                stop_reason = "empty_page"
                break
            if isinstance(total, int) and len(collected) >= total:
                stop_reason = "total_reached"
                break

            next_url = data.get("next_url")
            candidate = None
            if isinstance(next_url, str) and next_url:
                candidate = self._normalize_page_size(
                    self._resolve_next_url(next_url, url)
                )
            if candidate is not None and candidate not in visited:
                resolved = candidate
            elif isinstance(total, int) and len(collected) < total:
                if candidate is not None:
                    logger.warning(
                        "Load-more URL for postcode %s repeats %s; advancing the "
                        "offset manually",
                        postcode,
                        candidate,
                    )
                resolved = self._advance_url(url)
            else:
                stop_reason = "no_next_url" if candidate is None else "repeated_url"
                break

            if resolved in visited:
                stop_reason = "repeated_url"
                break
            url = resolved
            await self._delay()
        else:
            stop_reason = "max_pages"

        region_complete = self._region_is_complete(
            stop_reason=stop_reason,
            expected_total=expected_total,
            collected=len(collected),
        )
        if not region_complete:
            self._mark_region_incomplete(postcode)
            logger.warning(
                "Jau Serve postcode %s is incomplete: stop_reason=%s collected=%d "
                "expected=%s",
                postcode,
                stop_reason,
                len(collected),
                "unknown" if expected_total is None else expected_total,
            )
        if (
            expected_total is not None
            and viewed_count is not None
            and viewed_count > len(collected)
        ):
            logger.warning(
                "Jau Serve postcode %s viewed %d products but parsed %d",
                postcode,
                viewed_count,
                len(collected),
            )

        logger.info(
            "Finished Jau Serve postcode %s: offers=%d pages_visited=%d "
            "tiles_raw=%d tiles_unique=%d duplicate_pages=%d stop_reason=%s "
            "viewed=%s expected=%s complete=%s elapsed=%.2fs",
            postcode,
            len(collected),
            pages_visited,
            tiles_raw,
            len(seen_pids),
            duplicate_pages,
            stop_reason,
            "unknown" if viewed_count is None else viewed_count,
            "unknown" if expected_total is None else expected_total,
            region_complete,
            asyncio.get_running_loop().time() - started,
        )
        return list(collected.values())

    def _region_is_complete(
        self,
        *,
        stop_reason: str,
        expected_total: int | None,
        collected: int,
    ) -> bool:
        """Return whether a region finished with a trustworthy result."""
        if expected_total is not None:
            return collected >= expected_total
        if stop_reason in {"empty_page", "page_error", "repeated_url", "max_pages"}:
            return False
        return True

    async def _wait_for_tiles(
        self, page: Page, expected_total: int | None, collected: int
    ) -> None:
        """Wait briefly for grid tiles when the page should still have products."""
        if expected_total is not None and collected >= expected_total:
            return
        try:
            await page.wait_for_selector(
                ".grid-tile[data-pid]",
                timeout=self.settings.jauserve_response_timeout_ms,
            )
        except PlaywrightTimeoutError:
            logger.debug(
                "No grid tiles appeared within %dms; extracting the page anyway",
                self.settings.jauserve_response_timeout_ms,
            )

    async def _goto_with_retry(self, page: Page, url: str) -> None:
        """Navigate to `url`, retrying transient failures with backoff."""
        total_attempts = len(self.RETRY_DELAYS_SECONDS) + 1
        for attempt in range(1, total_attempts + 1):
            try:
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.scraper_timeout_ms,
                )
                if response is not None and response.status >= 400:
                    raise CollectorError(
                        f"Failed to load {url!r}: HTTP {response.status}"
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

    async def _extract_page(self, page: Page) -> dict[str, Any]:
        """Extract tiles, the results total, and the load-more URL from the page."""
        data = await page.evaluate(self.EXTRACT_SCRIPT)
        return data if isinstance(data, dict) else {}

    def _resolve_next_url(self, next_url: str, current_url: str | None = None) -> str:
        """Resolve a relative load-more URL and reject foreign hosts."""
        base = current_url or f"{self.base_url}/"
        resolved = urljoin(base, next_url)
        self.ensure_same_site(resolved)
        return resolved

    def _advance_url(self, url: str) -> str:
        """Increment the `start` offset of a pagination URL as a fallback."""
        parsed = urlparse(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        try:
            start = int(query.get("start", ["0"])[0])
        except ValueError:
            start = 0
        try:
            step = int(query.get("sz", [str(self.page_size)])[0])
        except ValueError:
            step = self.page_size
        query["start"] = [str(start + step)]
        return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))

    def _normalize_page_size(self, url: str) -> str:
        """Force the configured grid page size on a load-more URL.

        Demandware's own `data-url` keeps the theme default (`sz=16`), so
        following it verbatim would silently shrink every page after the first.
        """
        parsed = urlparse(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        query["sz"] = [str(self.page_size)]
        return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))

    async def _delay(self) -> None:
        """Wait a random delay between page requests."""
        delay = random.uniform(
            self.settings.scraper_min_delay_seconds,
            self.settings.scraper_max_delay_seconds,
        )
        logger.debug("Waiting %.2fs before the next page", delay)
        await asyncio.sleep(delay)
