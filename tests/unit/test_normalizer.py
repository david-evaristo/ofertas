"""Unit tests for HTML cleanup, hashing, category extraction, and offer normalization."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.exceptions import ParserError
from app.domain.schemas import RawOffer
from app.processing.categories import category_from_paths, extract_category_name, slugify
from app.processing.normalizer import (
    clean_html,
    make_content_hash,
    make_dedup_key,
    normalize_ean,
    normalize_offer,
)

VALID_UNTIL = datetime(2027, 12, 11, 16, 46, 43, tzinfo=UTC)


def test_clean_html_removes_tags_and_entities() -> None:
    """Strip tags, decode entities, and collapse whitespace to a single space."""
    assert clean_html("<p>Hello <strong>World</strong></p>") == "Hello World"
    assert clean_html("<ul><li>Convenience</li><li>Quality</li></ul>") == "Convenience Quality"
    assert clean_html("Beans &amp; rice<br>type 1") == "Beans & rice type 1"
    assert clean_html(None) is None
    assert clean_html("<p>   </p>") is None


def test_dedup_key_is_stable_across_case_accents_and_spacing() -> None:
    """Ignore case, accents, and spacing so the same product keeps one identity.

    The accented input is intentional: it verifies that deduplication is
    accent-insensitive.
    """
    first = make_dedup_key("Feijão Carioca 1kg", "Broto Legal", "un")
    second = make_dedup_key("  FEIJAO   Carioca 1kg ", "BROTO LEGAL", "UN")

    assert first == second
    assert len(first) == 40


def test_dedup_key_changes_with_brand() -> None:
    """Produce a different deduplication key when the brand changes."""
    assert make_dedup_key("Beans", "Brand A", "un") != make_dedup_key("Beans", "Brand B", "un")


def test_content_hash_changes_only_with_relevant_content() -> None:
    """Hash only price, validity, and campaign data, regardless of campaign order."""
    base = dict(
        current_price=Decimal("8.79"),
        previous_price=Decimal("9.49"),
        valid_until=VALID_UNTIL,
        campaign_tags=["Weekly Deals", "Loyalty Deals"],
    )

    assert make_content_hash(**base) == make_content_hash(**base)  # type: ignore[arg-type]
    # Campaign order does not matter, but the set of campaigns does
    assert make_content_hash(**base) == make_content_hash(  # type: ignore[arg-type]
        **{**base, "campaign_tags": ["Loyalty Deals", "Weekly Deals"]}
    )
    assert make_content_hash(**base) != make_content_hash(  # type: ignore[arg-type]
        **{**base, "campaign_tags": ["Weekly Deals"]}
    )
    assert make_content_hash(**base) != make_content_hash(  # type: ignore[arg-type]
        **{**base, "current_price": Decimal("8.49")}
    )


def test_category_from_vtex_tree() -> None:
    """Select the leaf of the deepest category path, independent of path order."""
    paths = [
        "/Grocery/Grains And Cereals/Beans/",
        "/Grocery/Grains And Cereals/",
        "/Grocery/",
    ]

    assert extract_category_name(paths) == "Beans"
    assert category_from_paths(paths) == ("Beans", "beans")
    assert category_from_paths(list(reversed(paths))) == ("Beans", "beans")


def test_category_fallback() -> None:
    """Return the configured default category when no path is available."""
    assert category_from_paths([]) == ("Sem Categoria", "sem-categoria")
    assert category_from_paths(None) == ("Sem Categoria", "sem-categoria")


def test_slugify() -> None:
    """Convert text to a lowercase ASCII slug, stripping accents and punctuation.

    The accented inputs are intentional: they verify accent removal.
    """
    assert slugify("Grãos E Cereais") == "graos-e-cereais"
    assert slugify("  Ação & Reação  ") == "acao-reacao"
    assert slugify("") == ""


def _raw_offer(**overrides: object) -> RawOffer:
    """Build a realistic collector payload from the captured Savegnago data."""
    data: dict[str, object] = {
        "supermarket_slug": "savegnago",
        "store_region_key": "13563-150",
        "external_id": "8917",
        "sku_id": "5512",
        "ean": "7896200115346",
        "name": "Feijão carioca Broto Legal 1kg",
        "description": (
            "<p><strong>Feijão Carioca</strong> - macio e saboroso.</p>"
            "<ul><li>1 kg</li></ul>"
        ),
        "brand": "BROTO LEGAL",
        "unit": "un",
        "image_url": "https://savegnagoio.vtexassets.com/arquivos/ids/397244/feijao.jpg",
        "category_path": ["/Mercearia/Grãos E Cereais/Feijão/", "/Mercearia/"],
        "raw_current_price": "R$ 8,79",
        "raw_previous_price": "R$ 9,49",
        "valid_until": VALID_UNTIL,
        "campaign_tags": ["Weekly Deals"],
        "source_url": "https://www.savegnago.com.br/promocoes",
    }
    data.update(overrides)
    return RawOffer.model_validate(data)


def test_normalize_offer_end_to_end() -> None:
    """Normalize a full collector payload into a validated `OfferIn`."""
    offer = normalize_offer(_raw_offer())

    assert offer.name == "Feijão carioca Broto Legal 1kg"
    assert offer.description == "Feijão Carioca - macio e saboroso. 1 kg"
    assert offer.current_price == Decimal("8.79")
    assert offer.previous_price == Decimal("9.49")
    assert offer.discount_pct == Decimal("7.38")
    assert offer.category_name == "Feijão"
    assert offer.category_slug == "feijao"
    assert offer.unit == "un"
    assert offer.dedup_key == make_dedup_key(offer.name, "BROTO LEGAL", "un")
    assert len(offer.content_hash) == 64


def test_normalize_offer_sanitizes_previous_price_and_defaults() -> None:
    """Drop a lower previous price and apply defaults for missing fields."""
    offer = normalize_offer(
        _raw_offer(raw_previous_price="R$ 5,00", unit=None, description=None, brand=None)
    )

    assert offer.previous_price is None
    assert offer.discount_pct is None
    assert offer.unit == "un"
    assert offer.description is None
    assert offer.brand is None


def test_normalize_offer_rejects_invalid_price() -> None:
    """Raise `ParserError` when the current price cannot be parsed."""
    with pytest.raises(ParserError):
        normalize_offer(_raw_offer(raw_current_price="indisponível"))


def test_normalize_offer_rejects_empty_name() -> None:
    """Raise `ParserError` when the product name is empty after cleanup."""
    with pytest.raises(ParserError):
        normalize_offer(_raw_offer(name="<p> </p>"))


def test_normalize_ean_validates_and_normalizes_gtin() -> None:
    """Validate GTIN check digits, pad UPC-12, and drop invalid barcodes."""
    assert normalize_ean("7894000050720") == "7894000050720"
    assert normalize_ean(" 7894-0000-5072-0 ") == "7894000050720"
    assert normalize_ean("736532813084") == "0736532813084"
    assert normalize_ean("78910003") == "78910003"
    assert normalize_ean("50196135") == "50196135"
    assert normalize_ean("17894000050727") == "17894000050727"
    assert normalize_ean("0") is None
    assert normalize_ean("0000000000000") is None
    assert normalize_ean("2000000000004") is None
    assert normalize_ean("00014403") is None
    assert normalize_ean("00012140") is None
    assert normalize_ean("00001113") is None
    assert normalize_ean("02000008") is None
    assert normalize_ean("20000004") is None
    assert normalize_ean("7894000050721") is None
    assert normalize_ean("abc") is None
    assert normalize_ean(None) is None


def test_normalize_offer_drops_invalid_ean() -> None:
    """Convert placeholder EAN values like '0' into None during normalization."""
    offer = normalize_offer(_raw_offer(ean="0"))
    assert offer.ean is None
