"""Playwright-based Jaú Serve collector for the São Carlos store regions."""

import asyncio
import logging
import random
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from playwright.async_api import BrowserContext, Page, async_playwright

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
    PAGE_SIZE: ClassVar[int] = 16
    MAX_PAGES: ClassVar[int] = 200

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
      const totalMatch = bodyText.match(/de\\s+(\\d+)\\s+produtos/i);
      const loadMore = Array.from(document.querySelectorAll('[data-url]'))
        .map((el) => el.getAttribute('data-url'))
        .find((url) => url && url.indexOf('Search-UpdateGrid') !== -1) || null;

      return {
        tiles: tiles,
        total: totalMatch ? parseInt(totalMatch[1], 10) : null,
        next_url: loadMore,
      };
    }
    """

    @property
    def base_url(self) -> str:
        """Return the configured Jaú Serve site root."""
        return self.settings.jauserve_base_url.rstrip("/")

    def store_selection_url(self, postcode: str) -> str:
        """Build the endpoint URL that selects a pickup store by postcode."""
        query = urlencode({"postcode": postcode})
        return f"{self.base_url}{self.SITE_PATH_PREFIX}/Delivery-SetPickupStore?{query}"

    def category_url(self, start: int = 0) -> str:
        """Build the promotion category URL for a given page offset."""
        query = urlencode(
            {"cgid": self.CATEGORY_ID, "start": start, "sz": self.PAGE_SIZE}
        )
        return f"{self.base_url}{self.SITE_PATH_PREFIX}/Search-Show?{query}"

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
                policy = await self._load_robots(context)
                page = await context.new_page()
                collected: dict[str, RawOffer] = {}
                for postcode in postcodes:
                    offers = await self._collect_store(page, policy, postcode)
                    for offer in offers:
                        key = f"{postcode}|{offer.external_id or offer.name}"
                        collected.setdefault(key, offer)
                logger.info(
                    "Collection finished for %s: postcodes=%s offers=%d",
                    self.slug,
                    ",".join(postcodes),
                    len(collected),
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
        logger.info("robots.txt loaded; offer pages will be validated before navigation")
        return policy

    async def _select_store(self, context: BrowserContext, postcode: str) -> None:
        """Select a pickup store so the site returns its assortment and prices."""
        url = self.store_selection_url(postcode)
        self.ensure_same_site(url)
        try:
            response = await context.request.get(
                url, timeout=self.settings.scraper_timeout_ms
            )
        except Exception as exc:  # noqa: BLE001 - surface any transport failure uniformly
            raise CollectorError(f"Could not select store for {postcode!r}") from exc

        if not response.ok:
            raise RegionNotConfiguredError(
                f"Store selection failed for {postcode!r}: HTTP {response.status}"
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
        await self._select_store(page.context, postcode)

        collected: dict[str, RawOffer] = {}
        url = self.category_url()
        visited: set[str] = set()
        seen_pids: set[str] = set()
        max_pages = self.settings.jauserve_max_pages
        started = asyncio.get_running_loop().time()
        pages_visited = 0
        tiles_raw = 0
        stop_reason = "unknown"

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
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.scraper_timeout_ms,
                )
            except Exception as exc:  # noqa: BLE001 - report the failing page uniformly
                raise CollectorError(f"Failed to load {url!r}: {exc}") from exc
            pages_visited += 1

            data = await self._extract_page(page)
            tiles = data.get("tiles") or []
            total = data.get("total")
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

            logger.info(
                "Page %d/%d for postcode %s: tiles_raw=%d tiles_unique=%d "
                "new=%d total_offers=%d expected=%s (%.2fs)",
                page_number,
                max_pages,
                postcode,
                len(tiles),
                len(seen_pids),
                new_items,
                len(collected),
                "unknown" if total is None else total,
                asyncio.get_running_loop().time() - page_started,
            )

            if not tiles:
                stop_reason = "empty_page"
                break
            if isinstance(total, int) and len(collected) >= total:
                stop_reason = "total_reached"
                break

            next_url = data.get("next_url")
            if isinstance(next_url, str) and next_url:
                resolved = self._resolve_next_url(next_url, url)
            elif isinstance(total, int) and len(collected) < total:
                resolved = self._advance_url(url)
            else:
                stop_reason = "no_next_url"
                break

            if resolved in visited:
                stop_reason = "repeated_url"
                break
            url = resolved
            await self._delay()
        else:
            stop_reason = "max_pages"

        logger.info(
            "Finished Jau Serve postcode %s: offers=%d pages_visited=%d "
            "tiles_raw=%d tiles_unique=%d stop_reason=%s elapsed=%.2fs",
            postcode,
            len(collected),
            pages_visited,
            tiles_raw,
            len(seen_pids),
            stop_reason,
            asyncio.get_running_loop().time() - started,
        )
        return list(collected.values())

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
        query["start"] = [str(start + self.PAGE_SIZE)]
        return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))

    async def _delay(self) -> None:
        """Wait a random delay between page requests."""
        delay = random.uniform(
            self.settings.scraper_min_delay_seconds,
            self.settings.scraper_max_delay_seconds,
        )
        logger.debug("Waiting %.2fs before the next page", delay)
        await asyncio.sleep(delay)
