"""Unit tests for the Savegnago parser, collector registry, and robots guard."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.collectors.base import RobotsPolicy, SupermarketCollector
from app.collectors.registry import CollectorRegistry, get_collector, registry
from app.collectors.savegnago.collector import SavegnagoCollector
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
