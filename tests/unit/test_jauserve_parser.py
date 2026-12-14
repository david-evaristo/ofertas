"""Unit tests for the Jaú Serve parser, collector helpers, and robots handling."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.collectors.base import RobotsPolicy
from app.collectors.jauserve.collector import JauServeCollector
from app.collectors.jauserve.parser import parse_tiles
from app.collectors.registry import get_collector, registry
from app.config import Settings
from app.domain.exceptions import CollectorError, RegionNotConfiguredError
from app.processing.normalizer import normalize_offer

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "jauserve_tiles.json"
REGION_KEY = "13560-190"


@pytest.fixture
def tiles() -> list[dict[str, Any]]:
    """Load the sanitized tile sample extracted from a real category page."""
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


class FakeResponse:
    """Minimal Playwright response used to test request handling offline."""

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


def test_parse_tiles_maps_full_tile(tiles: list[dict[str, Any]]) -> None:
    """Map a complete tile preserving identifiers, prices, tags, and URLs."""
    offers = parse_tiles(tiles, store_region_key=REGION_KEY)

    assert len(offers) == 3
    offer = offers[0]

    assert offer.supermarket_slug == "jauserve"
    assert offer.store_region_key == REGION_KEY
    assert offer.external_id == "7891000315507"
    assert offer.sku_id == "SKU-1001"
    assert offer.ean == "7891000315507"
    assert offer.name == "Sparkling Water 1.5L"
    assert offer.brand is None
    assert offer.unit is None
    assert offer.image_url == (
        "https://www.jauserve.com.br/dw/image/v2/example/1001.jpg"
    )
    assert offer.category_path == ["Promocoes e Ofertas"]
    assert Decimal(str(offer.raw_current_price)) == Decimal("23.90")
    assert Decimal(str(offer.raw_previous_price)) == Decimal("29.90")
    assert offer.valid_until is None
    assert offer.campaign_tags == [
        "Oferta",
        "Cliente Plus",
        "FRETE GRATIS",
        "50% OFF",
    ]
    assert offer.source_url == "https://www.jauserve.com.br/7891000315507.html"


def test_parse_tiles_handles_missing_previous_price(
    tiles: list[dict[str, Any]],
) -> None:
    """Keep tiles without a list price and leave the previous price empty."""
    offers = parse_tiles(tiles)
    bread = next(offer for offer in offers if offer.external_id == "7890000000001")

    assert bread.raw_previous_price is None
    assert Decimal(str(bread.raw_current_price)) == Decimal("8.49")
    assert bread.campaign_tags == ["Especial"]


def test_parse_tiles_sets_ean_only_for_valid_gtin_pids(
    tiles: list[dict[str, Any]],
) -> None:
    """Validate GTIN check digits and normalize UPC-12 to EAN-13."""
    offers = parse_tiles(tiles)
    by_id = {offer.external_id: offer for offer in offers}

    assert by_id["7891000315507"].ean == "7891000315507"
    assert by_id["2813"].ean is None

    upc_offers = parse_tiles(
        [{"pid": "736532813084", "name": "Jam 380g", "current_price": "19.90"}]
    )
    assert upc_offers[0].ean == "0736532813084"
    assert upc_offers[0].external_id == "736532813084"


def test_parse_tiles_rejects_pids_with_invalid_check_digits() -> None:
    """Keep the pid as external id but do not treat it as a valid EAN."""
    offers = parse_tiles(
        [{"pid": "7891234567890", "name": "Invalid barcode", "current_price": "9.90"}]
    )

    assert offers[0].external_id == "7891234567890"
    assert offers[0].ean is None


def test_parse_tiles_deduplicates_by_external_id(
    tiles: list[dict[str, Any]],
) -> None:
    """Keep the first occurrence when the same product repeats across pages."""
    offers = parse_tiles(tiles)
    ids = [offer.external_id for offer in offers]

    assert ids.count("7891000315507") == 1


def test_parse_tiles_skips_incomplete_tiles(tiles: list[dict[str, Any]]) -> None:
    """Skip tiles without a name or current price."""
    offers = parse_tiles(tiles)

    assert all(offer.name for offer in offers)
    assert "7890000000003" not in {offer.external_id for offer in offers}


def test_parse_tiles_filters_items_without_discount(
    tiles: list[dict[str, Any]],
) -> None:
    """Drop tiles whose previous price is missing or not above the current one."""
    offers = parse_tiles(tiles, only_discounted=True)

    assert {offer.external_id for offer in offers} == {"7891000315507", "2813"}


def test_parse_tiles_normalizes_into_valid_offer(
    tiles: list[dict[str, Any]],
) -> None:
    """Produce a raw offer accepted by the existing normalizer."""
    raw = parse_tiles(tiles, store_region_key=REGION_KEY)[0]
    normalized = normalize_offer(raw)

    assert normalized.name == "Sparkling Water 1.5L"
    assert normalized.current_price == Decimal("23.90")
    assert normalized.previous_price == Decimal("29.90")
    assert normalized.discount_pct == Decimal("20.07")
    assert normalized.category_name == "Promocoes e Ofertas"
    assert normalized.category_slug == "promocoes-e-ofertas"
    assert normalized.unit == "un"
    assert normalized.store_region_key == REGION_KEY


def test_registry_exposes_jauserve_collector() -> None:
    """Register the Jaú Serve collector under its slug."""
    assert "jauserve" in registry

    collector = get_collector("jauserve")
    assert isinstance(collector, JauServeCollector)
    assert collector.slug == "jauserve"
    assert collector.base_url == "https://www.jauserve.com.br"


def test_collector_builds_store_and_category_urls() -> None:
    """Build the store selection and category pages for a postcode."""
    collector = JauServeCollector()

    assert collector.store_selection_url("13560-190") == (
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Delivery-SetPickupStore?postcode=13560-190"
    )
    assert collector.category_url(0) == (
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Search-Show?cgid=Rotina&start=0&sz=200"
    )
    assert "start=16" in collector.category_url(16)
    assert collector.fragment_url(0) == (
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Search-UpdateGrid?cgid=Rotina&pmin=0%2C01&start=0&sz=200"
    )
    assert "start=32" in collector.fragment_url(32)


def test_collector_uses_configured_page_size() -> None:
    """Honor the configured grid page size in every generated URL."""
    collector = JauServeCollector(Settings(jauserve_page_size=100))

    assert "sz=100" in collector.category_url(0)
    assert "sz=100" in collector.fragment_url(0)
    advanced = collector._advance_url(
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Search-UpdateGrid?cgid=Rotina&start=100&sz=100"
    )
    assert "start=200" in advanced


def test_collector_forces_page_size_on_load_more_urls() -> None:
    """Override the site's default page size when following load-more URLs."""
    collector = JauServeCollector(Settings(_env_file=None))  # type: ignore[call-arg]

    normalized = collector._normalize_page_size(
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Search-UpdateGrid?cgid=Rotina&start=200&sz=16"
    )

    assert "start=200" in normalized
    assert "sz=200" in normalized


def test_collector_resolves_and_validates_next_url() -> None:
    """Resolve relative load-more URLs and reject foreign hosts."""
    collector = JauServeCollector()

    resolved = collector._resolve_next_url("/on/demandware.store/Sites-JauServe-Site/x")
    assert resolved == "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/x"

    current = (
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Search-Show?cgid=Rotina&start=0&sz=16"
    )
    relative = collector._resolve_next_url("Search-UpdateGrid?start=16&sz=16", current)
    assert relative == (
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Search-UpdateGrid?start=16&sz=16"
    )

    with pytest.raises(CollectorError):
        collector._resolve_next_url("https://example.com/on/demandware.store/x")


def test_collector_advances_pagination_offset() -> None:
    """Increment the `start` parameter when the load-more button is missing."""
    collector = JauServeCollector()

    advanced = collector._advance_url(
        "https://www.jauserve.com.br/on/demandware.store/Sites-JauServe-Site/"
        "pt_BR/Search-UpdateGrid?cgid=Rotina&start=16&sz=16"
    )

    assert "start=32" in advanced
    assert "cgid=Rotina" in advanced


async def test_load_robots_allows_missing_file() -> None:
    """Treat a 404 robots.txt as unrestricted access with a warning."""
    context = FakeContext(FakeResponse(404))
    collector = JauServeCollector()

    policy = await collector._load_robots(context)  # type: ignore[arg-type]

    assert isinstance(policy, RobotsPolicy)
    assert policy.can_fetch("https://www.jauserve.com.br/on/demandware.store/x")


async def test_load_robots_rejects_server_errors() -> None:
    """Still fail the collection when robots.txt returns an unexpected status."""
    context = FakeContext(FakeResponse(500))
    collector = JauServeCollector()

    with pytest.raises(CollectorError):
        await collector._load_robots(context)  # type: ignore[arg-type]


async def test_select_store_validates_payload() -> None:
    """Accept a successful store selection and reject an unsuccessful one."""
    collector = JauServeCollector()
    policy = RobotsPolicy("", collector.user_agent)
    success = FakeContext(FakeResponse(json_data={"data": "success"}))
    await collector._select_store(  # type: ignore[arg-type]
        success, "13560-190", policy
    )
    assert success.request.url.endswith("postcode=13560-190")

    failure = FakeContext(FakeResponse(json_data={"data": "error"}))
    with pytest.raises(RegionNotConfiguredError):
        await collector._select_store(failure, "13560-190", policy)  # type: ignore[arg-type]


def test_settings_split_store_postcodes() -> None:
    """Parse comma-separated postcodes without duplicates or blank entries."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        jauserve_store_postcodes="13560-190, 13560-462,13560-190, ",
    )

    assert settings.jauserve_postcodes == ["13560-190", "13560-462"]
