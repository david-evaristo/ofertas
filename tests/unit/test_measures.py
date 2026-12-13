"""Unit tests for measure extraction and unit price computation."""

from decimal import Decimal

import pytest

from app.processing.measures import (
    compute_unit_price,
    extract_linear_dimensions_cm,
    extract_measure,
    normalize_measure_pair,
)


@pytest.mark.parametrize(
    ("name", "unit", "expected_unit", "expected_qty"),
    [
        ("Detergente em po Omo Caixa 1,4 kg", "1,4kg", "kg", Decimal("1.4")),
        ("Lava Roupas em Po Omo 720g", "720g", "kg", Decimal("0.72")),
        ("Azeite Extra Virgem Gallo Vidro 250ml", "250ml", "l", Decimal("0.25")),
        ("Amaciante Ype 2L", "2L", "l", Decimal("2")),
        ("Cerveja Lata 12x350ml", "un", "l", Decimal("4.2")),
        ("Absorvente Sym Suave c/8 Unidades", "c/8 Unidades", "un", Decimal("8")),
        ("Papel Higienico Neve 12 rolos", "un", "un", Decimal("12")),
        ("Contra File Bovino", "kg", "kg", Decimal("1")),
        ("Abacaxi Perola", "un", "un", Decimal("1")),
        ("Cerveja Brahma 350ml com 12 unidades", "un", "l", Decimal("4.2")),
        ("Creme Dental Colgate 70g com 3 unidades", "un", "kg", Decimal("0.21")),
        ("Papel higienico leve 16 pague 15 rolos", "un", "un", Decimal("16")),
        ("Sabonete Dove 90g leve 3 pague 2", "un", "kg", Decimal("0.27")),
        ("Jogo de tacas para sorvete Austin", "250ml com 6 unidades", "un", Decimal("6")),
        ("Castanha Para Raiz Do Bem140G Sem Casca", "140g", "kg", Decimal("0.14")),
        ("Nozes Raiz Bem 95Gg Sem casca", "un", "kg", Decimal("0.095")),
    ],
)
def test_extract_measure_parses_common_formats(
    name: str,
    unit: str | None,
    expected_unit: str,
    expected_qty: Decimal,
) -> None:
    """Extract canonical base_unit and base_quantity from names and units."""
    result = extract_measure(name, unit)
    assert result is not None
    assert result.base_unit == expected_unit
    assert result.base_quantity == expected_qty


def test_extract_measure_returns_none_when_ambiguous() -> None:
    """Return None when neither name nor unit encodes a measurable quantity."""
    assert extract_measure("Fralda Personal Baby Premium Tamanhos", None) is None
    assert extract_measure("", "") is None


def test_compute_unit_price() -> None:
    """Calculate rounded price per base unit and reject non-positive inputs."""
    assert compute_unit_price(Decimal("13.99"), Decimal("0.72")) == Decimal("19.43")
    assert compute_unit_price(Decimal("18.99"), Decimal("1.4")) == Decimal("13.56")
    assert compute_unit_price(Decimal("10.00"), None) is None
    assert compute_unit_price(Decimal("10.00"), Decimal("0")) is None


def test_normalize_measure_pair() -> None:
    """Accept valid base_unit/base_quantity pairs and reject invalid ones."""
    valid = normalize_measure_pair("kg", 0.5)
    assert valid is not None
    assert valid.base_unit == "kg"
    assert valid.base_quantity == Decimal("0.5")
    assert normalize_measure_pair("ml", 500) is None
    assert normalize_measure_pair("kg", 0) is None


def test_extract_linear_dimensions_cm() -> None:
    """Extract normalized centimeter dimensions from product names."""
    assert extract_linear_dimensions_cm("Frigideira Tramontina Loreto 28cm") == (Decimal("28"),)
    assert extract_linear_dimensions_cm("Prato de vidro Star fundo 23,5cm") == (Decimal("23.5"),)
    assert extract_linear_dimensions_cm("Arroz Branco 5kg") == ()
