"""Unit tests for deterministic PDF XObject product image extraction."""

from pathlib import Path

import pymupdf

from app.processing.pdf_image_extractor import (
    extract_page_candidates,
    match_product_to_pdf_image,
    save_xobject_png,
)


def _make_png_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Create a solid-color PNG in memory via PyMuPDF."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pix.set_rect(pix.irect, rgb)
    return pix.tobytes("png")


def test_extract_and_match_pdf_xobject_skips_background(tmp_path: Path) -> None:
    """Matcher should ignore full-page backgrounds and pick the image below text."""
    pdf_path = tmp_path / "flyer.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)

    # Full-page background image (must be filtered out).
    page.insert_image(
        pymupdf.Rect(0, 0, 600, 800),
        stream=_make_png_bytes(600, 800, (240, 240, 200)),
    )
    # Product title + image directly below it.
    page.insert_text((80, 120), "Panettone Bauducco Frutas 400g", fontsize=12)
    page.insert_image(
        pymupdf.Rect(80, 140, 220, 280),
        stream=_make_png_bytes(140, 140, (200, 60, 40)),
    )
    # Unrelated product elsewhere on the page.
    page.insert_text((80, 420), "Detergente Limpol 500ml", fontsize=12)
    page.insert_image(
        pymupdf.Rect(80, 440, 180, 560),
        stream=_make_png_bytes(100, 120, (40, 120, 200)),
    )
    doc.save(str(pdf_path))
    doc.close()

    with pymupdf.open(pdf_path) as reopened:
        text_blocks, candidates = extract_page_candidates(reopened[0])
        assert len(candidates) == 2  # background excluded

        matched = match_product_to_pdf_image(
            name="Panettone Bauducco frutas 400g",
            brand="Bauducco",
            text_blocks=text_blocks,
            image_candidates=candidates,
        )
        assert matched is not None
        assert matched.width == 140
        assert matched.height == 140

        dest = tmp_path / "out" / "panettone.png"
        save_xobject_png(reopened, matched, dest)
        assert dest.exists()
        assert dest.stat().st_size > 0
        # Idempotent second call
        assert save_xobject_png(reopened, matched, dest) == dest
