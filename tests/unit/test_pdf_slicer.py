"""Unit tests for PDF diagnostics and overlapping band slicing."""

from pathlib import Path

import pymupdf
import pytest

from app.domain.exceptions import ParserError
from app.processing.pdf_slicer import diagnose_pdf, slice_pdf_to_bands


def _make_synthetic_pdf(page_count: int = 2, *, with_text: bool = False) -> bytes:
    """Create a synthetic in-memory PDF for offline slicing tests."""
    doc = pymupdf.open()
    for page_idx in range(page_count):
        page = doc.new_page(width=595, height=842)
        if with_text:
            page.insert_text((72, 100), f"Flyer page {page_idx + 1}")
        else:
            shape = page.new_shape()
            shape.draw_rect(pymupdf.Rect(20, 20, 575, 822))
            shape.finish(color=(0.1, 0.2, 0.8), fill=(0.95, 0.95, 0.95))
            shape.commit()
    try:
        return doc.tobytes()
    finally:
        doc.close()


def test_diagnose_pdf_reports_pages_and_chars(tmp_path: Path) -> None:
    """Report page count, dimensions, and character count for bytes and file paths."""
    pdf_bytes = _make_synthetic_pdf(page_count=2, with_text=False)
    diag = diagnose_pdf(pdf_bytes)
    assert diag.page_count == 2
    assert len(diag.page_sizes) == 2
    assert diag.page_sizes[0] == (595.0, 842.0)
    assert diag.total_chars == 0

    pdf_file = tmp_path / "flyer.pdf"
    pdf_file.write_bytes(_make_synthetic_pdf(page_count=1, with_text=True))
    file_diag = diagnose_pdf(pdf_file)
    assert file_diag.page_count == 1
    assert file_diag.total_chars > 0


def test_slice_pdf_to_bands_produces_overlapping_png_bands() -> None:
    """Slice each page into the configured number of PNG bands with overlap."""
    pdf_bytes = _make_synthetic_pdf(page_count=2)
    bands = slice_pdf_to_bands(
        pdf_bytes,
        dpi=72,
        bands_per_page=3,
        overlap_ratio=0.15,
    )

    assert len(bands) == 6
    assert [(b.page_number, b.band_index) for b in bands] == [
        (1, 0),
        (1, 1),
        (1, 2),
        (2, 0),
        (2, 1),
        (2, 2),
    ]
    for band in bands:
        assert band.mime_type == "image/png"
        assert band.image_bytes.startswith(b"\x89PNG")
        assert band.width == 595
        assert band.height > 280

    # Middle band has overlap on both top and bottom, so it is taller than edge bands.
    assert bands[1].height > bands[0].height
    assert bands[1].height > bands[2].height


def test_slice_pdf_validates_inputs_and_corrupt_bytes() -> None:
    """Reject invalid slicing parameters and corrupt PDF payloads."""
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", dpi=50)
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", bands_per_page=0)
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", overlap_ratio=0.6)
    with pytest.raises(ParserError):
        diagnose_pdf(b"not a pdf")
