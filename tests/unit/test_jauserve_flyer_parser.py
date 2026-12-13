"""Unit tests for the Jaú Serve physical flyer HTML parser and PDF storage."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.collectors.jauserve.flyer_parser import (
    cleanup_expired_flyers,
    extract_valid_until_from_text,
    parse_flyer_listing_html,
    save_flyer_pdf,
)

LISTING_URL = "https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/"

SAMPLE_LISTING_HTML = """
<div class="tabloid-grid">
  <article class="tabloid-card">
    <h3>Ofertas Final de Semana</h3>
    <p>Valido de 11/12/2026 ate 13/12/2026</p>
    <a href="/wp-content/uploads/2026/12/jau_serve_weekend_11_a_13.pdf">Baixar</a>
  </article>
  <article class="tabloid-card">
    <h3>Exclusivas JS Card</h3>
    <p>Ofertas validas ate 20/12</p>
    <a href="https://jauservesupermercados.com.br/wp-content/uploads/2026/12/js_card.pdf?v=2">
      Ver Tabloide
    </a>
  </article>
  <article class="tabloid-card">
    <h3>Ofertas Final de Semana</h3>
    <a href="/wp-content/uploads/2026/12/jau_serve_weekend_11_a_13.pdf">Duplicate link</a>
  </article>
</div>
"""


def test_parse_flyer_listing_html_extracts_unique_campaigns_and_dates() -> None:
    """Parse unique flyer PDF links, titles, and expiration dates from HTML."""
    items = parse_flyer_listing_html(
        SAMPLE_LISTING_HTML,
        listing_url=LISTING_URL,
        reference_year=2026,
    )

    assert len(items) == 2
    assert items[0].title == "Ofertas Final de Semana"
    assert items[0].campaign_key == "jau-serve-weekend-11-a-13"
    assert (
        items[0].pdf_url
        == "https://jauservesupermercados.com.br/wp-content/uploads/2026/12/jau_serve_weekend_11_a_13.pdf"
    )
    assert items[0].html_valid_until == "2026-12-13"

    assert items[1].title == "Exclusivas JS Card"
    assert items[1].campaign_key == "js-card"
    assert items[1].html_valid_until == "2026-12-20"


def test_extract_valid_until_handles_invalid_and_missing_dates() -> None:
    """Return None when dates are missing or invalid."""
    assert extract_valid_until_from_text("No date here") is None
    assert extract_valid_until_from_text("Valido ate 31/02/2026") is None
    assert extract_valid_until_from_text("De 10/12 a 15/12/2026") == "2026-12-15"


def test_save_flyer_pdf_and_cleanup_expired(tmp_path: Path) -> None:
    """Save PDFs by SHA-256 idempotently and clean up expired files."""
    payload = b"%PDF-1.4\nfake pdf bytes"
    sha256, path1, size = save_flyer_pdf(payload, tmp_path, supermarket_slug="jauserve")
    sha256_again, path2, size_again = save_flyer_pdf(
        payload, tmp_path, supermarket_slug="jauserve"
    )

    assert sha256 == sha256_again
    assert path1 == path2
    assert path1.exists()
    assert path1.name == f"{sha256}.pdf"
    assert size == size_again == len(payload)

    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    old_ts = (now - timedelta(days=45)).timestamp()
    os.utime(path1, (old_ts, old_ts))

    removed = cleanup_expired_flyers(
        tmp_path, retention_days=30, supermarket_slug="jauserve", now=now
    )
    assert removed == 1
    assert not path1.exists()
