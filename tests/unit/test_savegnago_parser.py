"""Unit tests for the Savegnago parser, collector registry, and robots guard."""

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.collectors.base import RobotsPolicy, SupermarketCollector
from app.collectors.registry import CollectorRegistry, get_collector, registry
from app.collectors.savegnago.collector import (
    ResponseStats,
    SavegnagoCollector,
    build_page_url,
    count_response_products,
    extract_cluster_urls,
)
from app.collectors.savegnago.parser import parse_products
from app.config import Settings
from app.domain.exceptions import (
    CollectorError,
    ParserError,
    RegionNotConfiguredError,
    RobotsDisallowedError,
)
from app.processing.normalizer import normalize_offer

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "savegnago_products.json"
SOURCE_URL = "https://www.savegnago.com.br/promocoes"
REGION_KEY = "13563-150"


@pytest.fixture
def payload() -> dict[str, Any]:
    """Load the real Savegnago `Products` payload captured during reconnaissance."""
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_parse_products_maps_real_fixture(payload: dict[str, Any]) -> None:
    """Map every fixture product and preserve the real VTEX fields."""
    offers = parse_products(
        payload,
        store_region_key=REGION_KEY,
        source_url=SOURCE_URL,
    )

    assert len(offers) == 6
    offer = offers[0]

    assert offer.supermarket_slug == "savegnago"
    assert offer.store_region_key == REGION_KEY
    assert offer.source_url == SOURCE_URL
    assert offer.external_id == "8917"
    assert offer.sku_id == "5512"
    assert offer.ean == "7896200115346"
    assert offer.name == "Feijão carioca Broto Legal 1kg"
    assert offer.brand == "BROTO LEGAL"
    assert offer.unit == "un"
    assert offer.image_url is not None
    assert offer.image_url.startswith("https://savegnagoio.vtexassets.com/")
    assert Decimal(str(offer.raw_current_price)) == Decimal("8.79")
    assert Decimal(str(offer.raw_previous_price)) == Decimal("9.49")
    assert offer.valid_until == datetime(2027, 12, 11, 16, 46, 43, tzinfo=UTC)
    assert offer.category_path[0] == "/Mercearia/Grãos E Cereais/Feijão/"
    assert "Ofertas da Semana" in offer.campaign_tags[2]


def test_parse_products_deduplicates_campaign_tags(payload: dict[str, Any]) -> None:
    """Keep campaign names unique and in payload order."""
    offers = parse_products(payload)

    tags = offers[1].campaign_tags
    assert tags
    assert len(tags) == len(set(tags))


def test_parse_products_keeps_raw_description_for_normalization(
    payload: dict[str, Any],
) -> None:
    """Leave HTML cleanup to the normalizer and produce a valid OfferIn."""
    raw = parse_products(payload, store_region_key=REGION_KEY)[0]
    assert raw.description is not None
    assert "<p>" in raw.description

    normalized = normalize_offer(raw)
    assert normalized.name == "Feijão carioca Broto Legal 1kg"
    assert normalized.current_price == Decimal("8.79")
    assert normalized.previous_price == Decimal("9.49")
    assert normalized.discount_pct == Decimal("7.38")
    assert normalized.category_slug == "feijao"
    assert normalized.description is not None
    assert "<" not in normalized.description


def test_parse_products_accepts_recon_wrapper(payload: dict[str, Any]) -> None:
    """Accept both the raw body and the reconnaissance `body` wrapper."""
    assert parse_products({"body": payload}) == parse_products(payload)


def test_parse_products_skips_incomplete_products() -> None:
    """Skip products without a name or price while keeping valid entries."""
    payload = {
        "data": {
            "products": [
                {"productId": "empty", "productName": "No price", "items": []},
                {"productId": "nameless", "items": []},
                {
                    "productId": "valid",
                    "productName": "Valid product",
                    "items": [
                        {
                            "itemId": "sku-1",
                            "sellers": [{"commertialOffer": {"Price": 2.5}}],
                        }
                    ],
                },
            ]
        }
    }

    offers = parse_products(payload)

    assert len(offers) == 1
    assert offers[0].external_id == "valid"
    assert offers[0].sku_id == "sku-1"


def test_parse_products_ignores_invalid_validity_dates() -> None:
    """Treat placeholder and malformed validity dates as missing."""
    for value in ("0001-01-01T00:00:00Z", "not-a-date", None):
        payload = {
            "data": {
                "products": [
                    {
                        "productId": "1",
                        "productName": "Product",
                        "items": [
                            {
                                "sellers": [
                                    {
                                        "commertialOffer": {
                                            "Price": 1.0,
                                            "PriceValidUntil": value,
                                        }
                                    }
                                ]
                            }
                        ],
                    }
                ]
            }
        }
        assert parse_products(payload)[0].valid_until is None


@pytest.mark.parametrize(
    "payload",
    [None, {}, {"data": {}}, {"data": {"products": "not-a-list"}}],
)
def test_parse_products_rejects_payloads_without_products(payload: object) -> None:
    """Raise a parser error when the payload does not contain a product list."""
    with pytest.raises(ParserError):
        parse_products(payload)


def test_registry_exposes_savegnago_collector() -> None:
    """Register the Savegnago collector and reject unknown slugs."""
    assert "savegnago" in registry

    collector = get_collector("savegnago")
    assert isinstance(collector, SavegnagoCollector)
    assert collector.slug == "savegnago"
    assert collector.base_url == "https://www.savegnago.com.br"

    with pytest.raises(CollectorError):
        get_collector("unknown")


def test_registry_registers_custom_collectors() -> None:
    """Allow new collectors to register by slug without core changes."""
    local = CollectorRegistry()

    @local.register("demo")
    class DemoCollector(SupermarketCollector):
        """Minimal collector used to exercise the registry."""

        slug = "demo"

        @property
        def base_url(self) -> str:
            """Return the demo site root."""
            return "https://example.com"

        async def collect(self) -> list:
            """Return an empty collection."""
            return []

    assert local.slugs() == ["demo"]
    assert isinstance(local.create("demo"), DemoCollector)
    with pytest.raises(ValueError):
        local.register("other")(DemoCollector)


def test_robots_policy_blocks_disallowed_urls() -> None:
    """Respect disallow rules while allowing offer pages."""
    policy = RobotsPolicy(
        """
        User-agent: *
        Disallow: /busca
        Disallow: /buscapagina
        """,
        "OffersSaoCarlosBot",
    )

    assert policy.can_fetch("https://www.savegnago.com.br/promocoes")
    policy.ensure_allowed("https://www.savegnago.com.br/ofertas-da-semana")

    assert not policy.can_fetch("https://www.savegnago.com.br/busca?q=rice")
    with pytest.raises(RobotsDisallowedError):
        policy.ensure_allowed("https://www.savegnago.com.br/busca?q=rice")


def test_collector_rejects_foreign_hosts() -> None:
    """Only navigate URLs that belong to the supermarket site."""
    collector = SavegnagoCollector()

    collector.ensure_same_site("https://www.savegnago.com.br/promocoes")
    with pytest.raises(CollectorError):
        collector.ensure_same_site("https://example.com/promocoes")


async def test_collect_requires_region_state(tmp_path: Path) -> None:
    """Fail before opening a browser when the regional session state is missing."""
    settings = Settings(savegnago_storage_state=tmp_path / "missing-state.json")
    collector = SavegnagoCollector(settings)

    with pytest.raises(RegionNotConfiguredError):
        await collector.collect()


def test_parse_products_supports_product_search_v3_shape(
    payload: dict[str, Any],
) -> None:
    """Parse `productSearchV3` responses nested under `data.productSearch.products`."""
    wrapped = {"data": {"productSearch": {"products": payload["data"]["products"]}}}

    offers = parse_products(
        wrapped,
        store_region_key=REGION_KEY,
        source_url="https://www.savegnago.com.br/ofertas-da-semana?page=2",
    )

    assert len(offers) == 6
    assert offers[0].external_id == "8917"


def test_extract_cluster_urls_normalizes_deduplicates_and_filters_robots() -> None:
    """Extract allowed cluster URLs in order while skipping external or blocked ones."""
    policy = RobotsPolicy(
        """
        User-agent: *
        Disallow: /9999*
        """,
        "OffersSaoCarlosBot",
    )
    hrefs = [
        "",
        "#top",
        "/4638?map=productClusterIds",
        "https://www.savegnago.com.br/4638?map=productClusterIds",
        "https://www.savegnago.com.br/141?map=productClusterIds&order=OrderByBestDiscountDESC",
        "/9999?map=productClusterIds",
        "https://example.com/4638?map=productClusterIds",
        "/ofertas-da-semana",
    ]

    result = extract_cluster_urls(
        hrefs,
        base_url="https://www.savegnago.com.br",
        policy=policy,
    )

    assert result == [
        "https://www.savegnago.com.br/4638?map=productClusterIds",
        "https://www.savegnago.com.br/141?map=productClusterIds&order=OrderByBestDiscountDESC",
    ]


def test_count_response_products_reads_raw_count_and_records_filtered() -> None:
    """Count every raw product and expose `recordsFiltered` when the payload has it."""
    payload = {
        "data": {
            "productSearch": {
                "recordsFiltered": 244,
                "products": [{"productId": "1"}, {"productId": "2"}],
            }
        }
    }

    assert count_response_products(payload) == (2, 244)
    assert count_response_products({"data": {"products": [{"productId": "1"}]}}) == (
        1,
        None,
    )
    assert count_response_products({"data": {}}) == (0, None)
    assert count_response_products(None) == (0, None)


def test_build_page_url_preserves_query_and_replaces_page() -> None:
    """Build paginated URLs without duplicating `page` or dropping existing params."""
    assert (
        build_page_url("https://www.savegnago.com.br/ofertas-da-semana", 2)
        == "https://www.savegnago.com.br/ofertas-da-semana?page=2"
    )
    assert (
        build_page_url("https://www.savegnago.com.br/4638?map=productClusterIds", 2)
        == "https://www.savegnago.com.br/4638?map=productClusterIds&page=2"
    )
    assert (
        build_page_url(
            "https://www.savegnago.com.br/4638?map=productClusterIds&page=1", 3
        )
        == "https://www.savegnago.com.br/4638?map=productClusterIds&page=3"
    )


def test_is_products_response_filters_host_and_operation() -> None:
    """Accept only supported VTEX product GraphQL operations on the Savegnago host."""
    collector = SavegnagoCollector()

    assert collector._is_products_response(
        "https://www.savegnago.com.br/_v/segment/graphql/v1?operationName=Products"
    )
    assert collector._is_products_response(
        "https://www.savegnago.com.br/_v/segment/graphql/v1?operationName=productSearchV3"
    )
    assert not collector._is_products_response(
        "https://www.savegnago.com.br/_v/segment/graphql/v1?operationName=facetsV2"
    )
    assert not collector._is_products_response(
        "https://example.com/_v/segment/graphql/v1?operationName=Products"
    )


class _FakeMouse:
    """Minimal Playwright mouse stub for offline collector pagination tests."""

    async def wheel(self, _dx: int, _dy: int) -> None:
        """No-op wheel scroll."""


class _FakeRequest:
    """Minimal Playwright request stub exposing its resource type."""

    def __init__(self, resource_type: str) -> None:
        """Store the request resource type."""
        self.resource_type = resource_type


class _FakeRoute:
    """Minimal Playwright route stub recording how it was handled."""

    def __init__(self, resource_type: str) -> None:
        """Store the request resource type and initialize handling flags."""
        self.request = _FakeRequest(resource_type)
        self.aborted = False
        self.continued = False

    async def abort(self) -> None:
        """Record that the request was aborted."""
        self.aborted = True

    async def continue_(self) -> None:
        """Record that the request was allowed to continue."""
        self.continued = True


class _FakeResponse:
    """Minimal Playwright response stub returning a prebuilt JSON payload."""

    def __init__(self, url: str, body: dict[str, Any]) -> None:
        """Store the response URL and JSON body."""
        self.url = url
        self._body = body

    async def json(self) -> dict[str, Any]:
        """Return the prebuilt JSON payload."""
        return self._body


class _FakeExpectResponse:
    """Async context manager stub mirroring `Page.expect_response`."""

    def __init__(self, page: "_FakePage", predicate: Any, timeout: int | None) -> None:
        """Store the page, predicate, and timeout used by the expectation."""
        self._page = page
        self._predicate = predicate
        self._timeout = timeout
        self._future: asyncio.Future[_FakeResponse] | None = None

    async def __aenter__(self) -> "_FakeExpectResponse":
        """Register a waiter resolved by the next matching response."""
        self._future = asyncio.get_running_loop().create_future()
        self._page._waiters.append((self._predicate, self._future))
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Raise a timeout when no matching response arrived during the block."""
        if self._future is not None:
            waiter = (self._predicate, self._future)
            if waiter in self._page._waiters:
                self._page._waiters.remove(waiter)
        if exc_type is not None:
            return False
        if self._future is None or not self._future.done():
            raise PlaywrightTimeoutError(
                f"No response matched within {self._timeout}ms"
            )
        return False

    @property
    async def value(self) -> _FakeResponse:
        """Return the matched response once the block exits."""
        assert self._future is not None
        return await self._future


class _FakePage:
    """Minimal Playwright page stub simulating navigation and GraphQL responses."""

    def __init__(
        self,
        responses_by_url: dict[str, list[dict[str, Any]]],
        *,
        failing_urls: set[str] | None = None,
        fail_once_urls: set[str] | None = None,
        cluster_hrefs: list[str] | None = None,
    ) -> None:
        """Configure per-URL payloads, failures, and showcase links."""
        self.url = "about:blank"
        self.mouse = _FakeMouse()
        self.visited: list[str] = []
        self.attempts: dict[str, int] = {}
        self._responses_by_url = responses_by_url
        self._failing_urls = failing_urls or set()
        self._fail_once_urls = fail_once_urls or set()
        self._cluster_hrefs = cluster_hrefs or []
        self._listeners: list[Any] = []
        self._waiters: list[tuple[Any, asyncio.Future[_FakeResponse]]] = []

    def on(self, event: str, callback: Any) -> None:
        """Register a response listener."""
        if event == "response":
            self._listeners.append(callback)

    def remove_listener(self, event: str, callback: Any) -> None:
        """Remove a registered response listener."""
        if event == "response" and callback in self._listeners:
            self._listeners.remove(callback)

    def expect_response(
        self, predicate: Any, timeout: int | None = None
    ) -> _FakeExpectResponse:
        """Return a context manager that resolves on the next matching response."""
        return _FakeExpectResponse(self, predicate, timeout)

    async def goto(self, url: str, **_kwargs: Any) -> None:
        """Simulate navigation and emit configured GraphQL responses."""
        self.visited.append(url)
        self.url = url
        self.attempts[url] = self.attempts.get(url, 0) + 1
        if url in self._failing_urls or (
            url in self._fail_once_urls and self.attempts[url] == 1
        ):
            raise RuntimeError(f"Simulated navigation failure for {url}")
        for body in self._responses_by_url.get(url, []):
            op = "productSearchV3" if "productSearch" in body.get("data", {}) else "Products"
            resp = _FakeResponse(
                f"https://www.savegnago.com.br/_v/segment/graphql/v1?operationName={op}",
                body,
            )
            for predicate, future in list(self._waiters):
                if not future.done() and predicate(resp):
                    future.set_result(resp)
            for listener in list(self._listeners):
                listener(resp)

    async def evaluate(self, _script: str) -> list[str]:
        """Return configured showcase cluster hrefs."""
        return list(self._cluster_hrefs)


def _search_payload(*product_ids: str) -> dict[str, Any]:
    """Build a minimal `productSearchV3` payload for pagination tests."""
    return {
        "data": {
            "productSearch": {
                "products": [
                    {
                        "productId": pid,
                        "productName": f"Product {pid}",
                        "items": [
                            {
                                "itemId": f"sku-{pid}",
                                "measurementUnit": "un",
                                "sellers": [{"commertialOffer": {"Price": 5.0}}],
                            }
                        ],
                    }
                    for pid in product_ids
                ]
            }
        }
    }


async def test_drain_tasks_collects_already_completed_tasks() -> None:
    """Keep completed parsing tasks in the set until their stats are collected."""

    async def handler() -> ResponseStats:
        """Return a stats object for an already finished response."""
        return ResponseStats(raw_count=24, records_filtered=245)

    collector = SavegnagoCollector()
    task = asyncio.create_task(handler())
    await task
    tasks = {task}

    stats = await collector._drain_tasks(tasks)

    assert stats == [ResponseStats(raw_count=24, records_filtered=245)]
    assert tasks == set()


async def test_goto_with_retry_recovers_from_transient_failure() -> None:
    """Retry a navigation that fails once and succeed on the next attempt."""
    collector = SavegnagoCollector()
    collector.RETRY_DELAYS_SECONDS = (0.0, 0.0)
    collector.NUDGE_DELAY_SECONDS = 0.0
    url = "https://www.savegnago.com.br/ofertas-da-semana"
    page = _FakePage({}, fail_once_urls={url})

    await collector._goto_with_retry(page, url)  # type: ignore[arg-type]

    assert page.attempts[url] == 2


async def test_goto_with_retry_raises_after_all_attempts() -> None:
    """Give up after the configured extra attempts when navigation keeps failing."""
    collector = SavegnagoCollector()
    collector.RETRY_DELAYS_SECONDS = (0.0, 0.0)
    collector.NUDGE_DELAY_SECONDS = 0.0
    url = "https://www.savegnago.com.br/ofertas-da-semana"
    page = _FakePage({}, failing_urls={url})

    with pytest.raises(RuntimeError, match="Simulated navigation failure"):
        await collector._goto_with_retry(page, url)  # type: ignore[arg-type]

    assert page.attempts[url] == 3


async def test_block_heavy_assets_aborts_only_heavy_resources() -> None:
    """Abort image, media, and font requests while letting others continue."""
    collector = SavegnagoCollector()

    for resource_type in ("image", "media", "font"):
        route = _FakeRoute(resource_type)
        await collector._block_heavy_assets(route)  # type: ignore[arg-type]
        assert route.aborted is True
        assert route.continued is False

    for resource_type in ("document", "script", "xhr", "fetch"):
        route = _FakeRoute(resource_type)
        await collector._block_heavy_assets(route)  # type: ignore[arg-type]
        assert route.aborted is False
        assert route.continued is True


async def test_load_listing_page_treats_timeout_as_empty_listing() -> None:
    """Treat a missing product response as an empty listing instead of a failure."""
    settings = Settings(
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        savegnago_response_timeout_ms=1_000,
    )
    collector = SavegnagoCollector(settings)
    collector.SCROLL_STEPS = 0
    collector.NUDGE_DELAY_SECONDS = 0.0
    url = "https://www.savegnago.com.br/descontos-save-ganhe"
    page = _FakePage({})

    await collector._load_listing_page(page, url)  # type: ignore[arg-type]

    assert page.visited == [url]
    assert collector.complete is True


async def test_collect_pages_stops_when_no_new_items_and_continues_after_failure() -> None:
    """Stop paginating a listing on empty pages and continue when one listing fails."""
    settings = Settings(
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        savegnago_max_pages=10,
        savegnago_page_size=2,
        savegnago_visit_showcase=True,
    )
    collector = SavegnagoCollector(settings)
    collector.SCROLL_STEPS = 0
    collector.RETRY_DELAYS_SECONDS = (0.0, 0.0)
    collector.NUDGE_DELAY_SECONDS = 0.0
    policy = RobotsPolicy("User-agent: *\nAllow: /", "OffersSaoCarlosBot")

    page = _FakePage(
        responses_by_url={
            "https://www.savegnago.com.br/promocoes": [],
            "https://www.savegnago.com.br/ofertas-da-semana": [_search_payload("1", "2")],
            "https://www.savegnago.com.br/ofertas-da-semana?page=2": [_search_payload("3")],
            "https://www.savegnago.com.br/ofertas-da-semana?page=3": [_search_payload("3")],
            "https://www.savegnago.com.br/ofertas-exclusivas-online": [_search_payload("4")],
            "https://www.savegnago.com.br/ofertas-exclusivas-online?page=2": [],
            "https://www.savegnago.com.br/4638?map=productClusterIds": [_search_payload("5")],
            "https://www.savegnago.com.br/4638?map=productClusterIds&page=2": [],
        },
        failing_urls={"https://www.savegnago.com.br/descontos-save-ganhe"},
        cluster_hrefs=["/4638?map=productClusterIds"],
    )

    offers = await collector._collect_pages(page, policy)  # type: ignore[arg-type]

    assert sorted(offer.external_id for offer in offers if offer.external_id) == [
        "1",
        "2",
        "3",
        "4",
        "5",
    ]
    assert "https://www.savegnago.com.br/ofertas-da-semana?page=4" not in page.visited
    assert "https://www.savegnago.com.br/4638?map=productClusterIds" in page.visited


async def test_collect_pages_skips_showcase_when_disabled() -> None:
    """Skip `/promocoes` and its clusters when the showcase visit is disabled."""
    settings = Settings(
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        savegnago_page_size=1,
        savegnago_visit_showcase=False,
    )
    collector = SavegnagoCollector(settings)
    collector.SCROLL_STEPS = 0
    collector.RETRY_DELAYS_SECONDS = (0.0, 0.0)
    collector.NUDGE_DELAY_SECONDS = 0.0
    policy = RobotsPolicy("User-agent: *\nAllow: /", "OffersSaoCarlosBot")

    page = _FakePage(
        responses_by_url={
            "https://www.savegnago.com.br/ofertas-da-semana": [_search_payload("1")],
            "https://www.savegnago.com.br/descontos-save-ganhe": [_search_payload("2")],
            "https://www.savegnago.com.br/ofertas-exclusivas-online": [_search_payload("3")],
        },
        cluster_hrefs=["/4638?map=productClusterIds"],
    )

    offers = await collector._collect_pages(page, policy)  # type: ignore[arg-type]

    assert [offer.external_id for offer in offers] == ["1", "2", "3"]
    assert "https://www.savegnago.com.br/promocoes" not in page.visited
    assert all("productClusterIds" not in url for url in page.visited)


async def test_collect_pages_continues_after_fully_duplicated_page() -> None:
    """A page whose products are all duplicates must not stop pagination."""
    settings = Settings(
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        savegnago_max_pages=10,
        savegnago_page_size=2,
    )
    collector = SavegnagoCollector(settings)
    collector.SCROLL_STEPS = 0
    collector.RETRY_DELAYS_SECONDS = (0.0, 0.0)
    collector.NUDGE_DELAY_SECONDS = 0.0
    policy = RobotsPolicy("User-agent: *\nAllow: /", "OffersSaoCarlosBot")

    page = _FakePage(
        responses_by_url={
            "https://www.savegnago.com.br/ofertas-da-semana": [_search_payload("1", "2")],
            "https://www.savegnago.com.br/ofertas-da-semana?page=2": [_search_payload("1", "2")],
            "https://www.savegnago.com.br/ofertas-da-semana?page=3": [_search_payload("3")],
        }
    )

    offers = await collector._collect_pages(page, policy)  # type: ignore[arg-type]

    assert [offer.external_id for offer in offers] == ["1", "2", "3"]
    assert "https://www.savegnago.com.br/ofertas-da-semana?page=3" in page.visited
    assert "https://www.savegnago.com.br/ofertas-da-semana?page=4" not in page.visited


async def test_collect_pages_respects_savegnago_max_pages() -> None:
    """Stop paginating once `savegnago_max_pages` is reached."""
    settings = Settings(
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        savegnago_max_pages=2,
        savegnago_page_size=1,
    )
    collector = SavegnagoCollector(settings)
    collector.SCROLL_STEPS = 0
    collector.RETRY_DELAYS_SECONDS = (0.0, 0.0)
    collector.NUDGE_DELAY_SECONDS = 0.0
    policy = RobotsPolicy("User-agent: *\nAllow: /", "OffersSaoCarlosBot")

    page = _FakePage(
        responses_by_url={
            "https://www.savegnago.com.br/ofertas-da-semana": [_search_payload("1")],
            "https://www.savegnago.com.br/ofertas-da-semana?page=2": [_search_payload("2")],
            "https://www.savegnago.com.br/ofertas-da-semana?page=3": [_search_payload("3")],
        }
    )

    offers = await collector._collect_pages(page, policy)  # type: ignore[arg-type]

    assert [offer.external_id for offer in offers] == ["1", "2"]
    assert "https://www.savegnago.com.br/ofertas-da-semana?page=3" not in page.visited
