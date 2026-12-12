"""Unit tests for the Super Tonin parser, collector helpers, and registry."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.collectors.base import RobotsPolicy
from app.collectors.registry import get_collector, registry
from app.collectors.supertonin.collector import SupertoninCollector
from app.collectors.supertonin.parser import (
    build_category_paths,
    extract_paginator,
    extract_total_pages,
    parse_products,
)
from app.config import Settings
from app.domain.exceptions import CollectorError
from app.processing.normalizer import normalize_offer

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "supertonin_offers.json"
TREE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "supertonin_tree.json"
REGION_KEY = "cd-8"


@pytest.fixture
def payload() -> dict[str, Any]:
    """Load the sanitized VipCommerce offers sample."""
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def category_paths() -> dict[int, list[str]]:
    """Build category paths from the sanitized category tree."""
    tree = json.loads(TREE_PATH.read_text(encoding="utf-8"))
    return build_category_paths(tree)


def test_parse_products_maps_full_product(
    payload: dict[str, Any],
    category_paths: dict[int, list[str]],
) -> None:
    """Map a complete product preserving identifiers, prices, and URLs."""
    offers = parse_products(
        payload,
        category_paths=category_paths,
        store_region_key=REGION_KEY,
    )

    assert len(offers) == 3
    offer = offers[0]

    assert offer.supermarket_slug == "supertonin"
    assert offer.store_region_key == REGION_KEY
    assert offer.external_id == "3"
    assert offer.sku_id == "SKU-15A"
    assert offer.ean == "7896200115346"
    assert offer.name == "Green Peas 500 g"
    assert offer.description == "Canned green peas"
    assert offer.brand == "Kodilar"
    assert offer.unit == "un"
    assert offer.category_path == ["Grocery/Canned Goods"]
    assert offer.image_url == (
        "https://produto-assets-vipcommerce-com-br.br-se1.magaluobjects.com/"
        "250x250/11111111-1111-1111-1111-111111111111.jpg"
    )
    assert Decimal(str(offer.raw_current_price)) == Decimal("8.99")
    assert Decimal(str(offer.raw_previous_price)) == Decimal("9.49")
    assert offer.campaign_tags == ["Super Tonin Deal"]
    assert offer.source_url == (
        "https://www.supertonin.com.br/produto/3/green-peas-500-g"
    )
    assert offer.valid_from is None
    assert offer.valid_until is None


def test_parse_products_handles_conditional_offer(
    payload: dict[str, Any],
    category_paths: dict[int, list[str]],
) -> None:
    """Keep the normal price and describe the condition through a campaign tag."""
    offers = parse_products(
        payload,
        category_paths=category_paths,
        store_region_key=REGION_KEY,
    )
    rice = next(offer for offer in offers if offer.external_id == "4")

    assert Decimal(str(rice.raw_current_price)) == Decimal("24.90")
    assert rice.raw_previous_price is None
    assert rice.unit == "kg"
    assert rice.brand == "Premium"
    assert rice.category_path == ["Grocery/Rice"]
    assert rice.campaign_tags == [
        "Buy More Save More",
        "4% a partir da 6ª unidade",
    ]


def test_parse_products_handles_product_without_offer(
    payload: dict[str, Any],
    category_paths: dict[int, list[str]],
) -> None:
    """Use the normal price for products that are not part of a campaign."""
    offers = parse_products(
        payload,
        category_paths=category_paths,
        store_region_key=REGION_KEY,
    )
    water = next(offer for offer in offers if offer.external_id == "5")

    assert Decimal(str(water.raw_current_price)) == Decimal("8.50")
    assert water.raw_previous_price is None
    assert water.campaign_tags == []
    assert water.unit == "gl"
    assert water.category_path == ["Beverages/Soft Drinks"]


def test_parse_products_skips_invalid_items(
    payload: dict[str, Any],
    category_paths: dict[int, list[str]],
) -> None:
    """Skip products without a valid current price."""
    offers = parse_products(payload, category_paths=category_paths, store_region_key=None)

    assert "6" not in {offer.external_id for offer in offers}
    assert all(offer.name for offer in offers)


def test_parse_products_deduplicates_by_product_id(
    payload: dict[str, Any],
    category_paths: dict[int, list[str]],
) -> None:
    """Keep the first occurrence when a product repeats in the payload."""
    product = payload["data"][0]
    duplicated = {"data": [product, dict(product)]}

    offers = parse_products(
        duplicated,
        category_paths=category_paths,
        store_region_key=REGION_KEY,
    )

    assert len(offers) == 1
    assert offers[0].external_id == "3"


def test_parse_products_uses_empty_path_for_unknown_category(
    payload: dict[str, Any],
) -> None:
    """Leave the category empty when the id is missing from the tree."""
    offers = parse_products(
        payload,
        category_paths={},
        store_region_key=REGION_KEY,
    )

    assert all(offer.category_path == [] for offer in offers)


def test_parse_products_normalizes_into_valid_offer(
    payload: dict[str, Any],
    category_paths: dict[int, list[str]],
) -> None:
    """Produce a raw offer accepted by the existing normalizer."""
    raw = parse_products(
        payload,
        category_paths=category_paths,
        store_region_key=REGION_KEY,
    )[0]
    normalized = normalize_offer(raw)

    assert normalized.name == "Green Peas 500 g"
    assert normalized.current_price == Decimal("8.99")
    assert normalized.previous_price == Decimal("9.49")
    assert normalized.discount_pct == Decimal("5.27")
    assert normalized.category_name == "Canned Goods"
    assert normalized.category_slug == "canned-goods"
    assert normalized.unit == "un"
    assert normalized.ean == "7896200115346"
    assert normalized.store_region_key == REGION_KEY


def test_build_category_paths_maps_departments_and_sections() -> None:
    """Build department/section paths from the nested category tree."""
    tree = json.loads(TREE_PATH.read_text(encoding="utf-8"))

    paths = build_category_paths(tree)

    assert paths[10] == ["Grocery"]
    assert paths[221] == ["Grocery/Canned Goods"]
    assert paths[222] == ["Grocery/Rice"]
    assert paths[30] == ["Beverages/Soft Drinks"]


def test_extract_paginator_reads_total_pages_and_items(payload: dict[str, Any]) -> None:
    """Read the paginator metadata at the top level and under `data`."""
    assert extract_paginator(payload)["total_pages"] == 63
    assert extract_total_pages(payload) == 63

    nested = {"data": {"products": [], "paginator": {"total_items": 250, "items_per_page": 100}}}
    assert extract_paginator(nested)["total_items"] == 250
    assert extract_total_pages(nested) == 3

    assert extract_paginator({"data": []}) == {}
    assert extract_total_pages({"data": []}) is None


def test_registry_exposes_supertonin_collector() -> None:
    """Register the Super Tonin collector under its slug."""
    assert "supertonin" in registry

    collector = get_collector("supertonin")
    assert isinstance(collector, SupertoninCollector)
    assert collector.slug == "supertonin"
    assert collector.base_url == "https://www.supertonin.com.br"


def test_collector_builds_offers_and_category_urls() -> None:
    """Build the offers page, listing page, and category tree endpoints."""
    collector = SupertoninCollector()

    assert collector.offers_url == "https://www.supertonin.com.br/ofertas"
    assert collector.offers_api_url("8", 2) == (
        "https://services.vipcommerce.com.br/api-admin/v1/org/346/filial/1/"
        "centro_distribuicao/8/loja/produtos/em-oferta?page=2&limit=100"
    )
    assert collector.category_tree_url("8") == (
        "https://services.vipcommerce.com.br/api-admin/v1/org/346/filial/1/"
        "centro_distribuicao/8/loja/"
        "classificacoes_mercadologicas/departamentos/arvore"
    )


def test_collector_recognizes_offers_response_url() -> None:
    """Match only the VipCommerce offers endpoint."""
    assert SupertoninCollector._is_offers_response(
        "https://services.vipcommerce.com.br/api-admin/v1/org/346/filial/1/"
        "centro_distribuicao/8/loja/produtos/em-oferta?page=1&limit=100"
    )
    assert not SupertoninCollector._is_offers_response(
        "https://services.vipcommerce.com.br/api-admin/v1/org/346/filial/1/"
        "centro_distribuicao/8/loja/classificacoes_mercadologicas/"
        "departamentos/arvore"
    )


def test_settings_split_distribution_center_ids() -> None:
    """Parse comma-separated distribution center ids without duplicates."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        supertonin_cd_ids_raw="8, 9,8, ",
    )

    assert settings.supertonin_cd_ids == ["8", "9"]


class FakeResponse:
    """Minimal Playwright response used to test robots handling offline."""

    def __init__(
        self,
        status: int = 200,
        *,
        text: str = "",
        json_data: object = None,
    ) -> None:
        """Store the status and payload returned to the collector."""
        self.status = status
        self.ok = 200 <= status < 300
        self._text = text
        self._json = json_data

    async def text(self) -> str:
        """Return the response body as text."""
        return self._text

    async def json(self) -> object:
        """Return the response body as JSON or fail like Playwright does."""
        if self._json is None:
            raise ValueError("Response has no JSON body")
        return self._json


class FakeRequest:
    """Minimal Playwright request context that returns a prepared response."""

    def __init__(self, response: FakeResponse) -> None:
        """Store the response that every request should return."""
        self._response = response

    async def get(self, url: str, timeout: int | None = None) -> FakeResponse:
        """Return the prepared response and record the requested URL."""
        self.url = url
        return self._response


class FakeContext:
    """Minimal browser context exposing only the request API."""

    def __init__(self, response: FakeResponse) -> None:
        """Build a request context around the prepared response."""
        self.request = FakeRequest(response)


async def test_load_robots_allows_missing_file() -> None:
    """Treat a 404 robots.txt as unrestricted access with a warning."""
    context = FakeContext(FakeResponse(404))
    collector = SupertoninCollector()

    policy = await collector._load_robots(context)  # type: ignore[arg-type]

    assert isinstance(policy, RobotsPolicy)
    assert policy.can_fetch("https://www.supertonin.com.br/ofertas")


async def test_load_robots_rejects_server_errors() -> None:
    """Still fail the collection when robots.txt returns an unexpected status."""
    context = FakeContext(FakeResponse(500))
    collector = SupertoninCollector()

    with pytest.raises(CollectorError):
        await collector._load_robots(context)  # type: ignore[arg-type]


class _FakeRequestHeaders:
    """Request stub exposing the headers sent during bootstrap."""

    def __init__(self, headers: dict[str, str]) -> None:
        """Store the headers returned by the request."""
        self.headers = headers


class _FakeBootstrapResponse:
    """Response stub returned by the fake offers page."""

    def __init__(
        self,
        *,
        status: int,
        url: str,
        payload: object,
        headers: dict[str, str],
    ) -> None:
        """Store status, URL, payload, and request headers."""
        self.status = status
        self.url = url
        self._payload = payload
        self.request = _FakeRequestHeaders(headers)

    async def json(self) -> object:
        """Return the configured JSON payload."""
        return self._payload


class _FakeExpectResponse:
    """Async context manager stub mirroring `Page.expect_response`."""

    def __init__(self, page: "_FakeSitePage", timeout: int | None) -> None:
        """Store the page and timeout used by the expectation."""
        self._page = page
        self._timeout = timeout
        self._future: asyncio.Future[_FakeBootstrapResponse] | None = None

    async def __aenter__(self) -> "_FakeExpectResponse":
        """Create the future resolved by the next navigation."""
        self._future = asyncio.get_running_loop().create_future()
        self._page.waiter = self._future
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        """Fail like Playwright when no matching response arrived."""
        if exc_type is not None:
            return False
        if self._future is None or not self._future.done():
            raise RuntimeError(f"No response matched within {self._timeout}ms")
        return False

    @property
    async def value(self) -> _FakeBootstrapResponse:
        """Return the matched response."""
        assert self._future is not None
        return await self._future


class _FakeSitePage:
    """Minimal page stub that emits one offers response on navigation."""

    def __init__(self, response: _FakeBootstrapResponse | None) -> None:
        """Store the response emitted after navigation."""
        self._response = response
        self.waiter: asyncio.Future[_FakeBootstrapResponse] | None = None
        self.visited: list[str] = []

    def expect_response(self, _predicate: Any, timeout: int | None = None) -> _FakeExpectResponse:
        """Return a context manager waiting for the response."""
        return _FakeExpectResponse(self, timeout)

    async def goto(self, url: str, **_kwargs: Any) -> None:
        """Record navigation and resolve the pending expectation."""
        self.visited.append(url)
        if self._response is not None and self.waiter is not None:
            self.waiter.set_result(self._response)


async def test_bootstrap_captures_session_headers() -> None:
    """Capture authentication headers and the first offers payload."""
    url = "https://services.vipcommerce.com.br/api-admin/v1/org/346/filial/1/centro_distribuicao/8/loja/produtos/em-oferta?page=1&limit=100"
    response = _FakeBootstrapResponse(
        status=200,
        url=url,
        payload={"data": [], "paginator": {"total_pages": 1}},
        headers={"authorization": "Bearer token", "domainkey": "supertonin.com.br"},
    )
    page = _FakeSitePage(response)
    collector = SupertoninCollector()

    bootstrap = await collector._bootstrap(page)  # type: ignore[arg-type]

    assert page.visited == ["https://www.supertonin.com.br/ofertas"]
    assert bootstrap.headers["authorization"] == "Bearer token"
    assert bootstrap.request_url == url
    assert extract_total_pages(bootstrap.payload) == 1


class _FakeGotoResponse:
    """Navigation response stub exposing only the HTTP status."""

    def __init__(self, status: int) -> None:
        """Store the HTTP status."""
        self.status = status


class _FakeApiPage:
    """Minimal API page stub serving prepared JSON bodies per URL."""

    def __init__(
        self,
        payloads: dict[str, object],
        *,
        fail_urls: set[str] | None = None,
        status_by_url: dict[str, int] | None = None,
    ) -> None:
        """Store payloads and failures used during navigation."""
        self._payloads = payloads
        self._fail_urls = fail_urls or set()
        self._status_by_url = status_by_url or {}
        self.visited: list[str] = []
        self.headers: dict[str, str] | None = None

    async def goto(self, url: str, **_kwargs: Any) -> _FakeGotoResponse:
        """Record navigation and return the configured status."""
        self.visited.append(url)
        if url in self._fail_urls:
            raise RuntimeError(f"Simulated navigation failure for {url}")
        return _FakeGotoResponse(self._status_by_url.get(url, 200))

    async def inner_text(self, _selector: str) -> str:
        """Return the JSON body prepared for the last visited URL."""
        return json.dumps(self._payloads[self.visited[-1]])

    async def set_extra_http_headers(self, headers: dict[str, str]) -> None:
        """Record the active extra headers."""
        self.headers = headers


def _page_payload(*product_ids: str, total_pages: int = 3) -> dict[str, Any]:
    """Build a minimal VipCommerce offers payload for pagination tests."""
    return {
        "data": [
            {
                "produto_id": product_id,
                "descricao": f"Product {product_id}",
                "preco": "10.00",
                "unidade_sigla": "UN",
                "classificacao_mercadologica_id": 221,
            }
            for product_id in product_ids
        ],
        "paginator": {
            "page": 1,
            "items_per_page": 100,
            "total_pages": total_pages,
            "total_items": 1000,
        },
    }


async def test_collect_cd_paginates_and_merges_offers() -> None:
    """Paginate a distribution center and deduplicate products across pages."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        supertonin_max_pages=5,
    )
    collector = SupertoninCollector(settings)
    tree = json.loads(TREE_PATH.read_text(encoding="utf-8"))
    page = _FakeApiPage(
        {
            collector.category_tree_url("8"): tree,
            collector.offers_api_url("8", 2): _page_payload("2", "3"),
            collector.offers_api_url("8", 3): _page_payload("4"),
        }
    )

    offers = await collector._collect_cd(
        page,  # type: ignore[arg-type]
        page,  # type: ignore[arg-type]
        {"authorization": "Bearer token"},
        "8",
        first_payload=_page_payload("1", "2"),
    )

    assert [offer.external_id for offer in offers] == ["1", "2", "3", "4"]
    assert all(offer.store_region_key == "cd-8" for offer in offers)
    assert all(offer.category_path == ["Grocery/Canned Goods"] for offer in offers)
    assert collector.complete is True


async def test_collect_cd_marks_partial_on_page_failure() -> None:
    """Keep the pages collected before a failure and mark the run incomplete."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        supertonin_max_pages=5,
    )
    collector = SupertoninCollector(settings)
    tree = json.loads(TREE_PATH.read_text(encoding="utf-8"))
    failing_url = collector.offers_api_url("8", 3)
    page = _FakeApiPage(
        {
            collector.category_tree_url("8"): tree,
            collector.offers_api_url("8", 2): _page_payload("2"),
        },
        fail_urls={failing_url},
    )

    offers = await collector._collect_cd(
        page,  # type: ignore[arg-type]
        page,  # type: ignore[arg-type]
        {"authorization": "Bearer token"},
        "8",
        first_payload=_page_payload("1"),
    )

    assert [offer.external_id for offer in offers] == ["1", "2"]
    assert collector.complete is False


async def test_collect_cd_respects_max_pages() -> None:
    """Stop pagination once the configured page limit is reached."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        scraper_min_delay_seconds=0.0,
        scraper_max_delay_seconds=0.0,
        supertonin_max_pages=2,
    )
    collector = SupertoninCollector(settings)
    tree = json.loads(TREE_PATH.read_text(encoding="utf-8"))
    page = _FakeApiPage(
        {
            collector.category_tree_url("8"): tree,
            collector.offers_api_url("8", 2): _page_payload("2"),
            collector.offers_api_url("8", 3): _page_payload("3"),
        }
    )

    offers = await collector._collect_cd(
        page,  # type: ignore[arg-type]
        page,  # type: ignore[arg-type]
        {"authorization": "Bearer token"},
        "8",
        first_payload=_page_payload("1"),
    )

    assert [offer.external_id for offer in offers] == ["1", "2"]
    assert collector.offers_api_url("8", 3) not in page.visited
