"""Unit tests for PDF diagnostics and overlapping band slicing."""

from pathlib import Path

import pymupdf
import pytest

from app.domain.exceptions import ParserError
from app.processing.pdf_slicer import (
    cleanup_expired_flyers,
    diagnose_pdf,
    save_flyer_pdf,
    slice_pdf_to_bands,
)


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


def test_slice_pdf_to_bands_produces_overlapping_jpeg_bands_by_default() -> None:
    """Slice each page into the configured number of JPEG bands with overlap by default."""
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
        assert band.mime_type == "image/jpeg"
        assert band.image_bytes.startswith(b"\xff\xd8\xff")
        assert band.width == 595
        assert band.height > 280

    # Middle band has overlap on both top and bottom, so it is taller than edge bands.
    assert bands[1].height > bands[0].height
    assert bands[1].height > bands[2].height


def test_slice_pdf_to_bands_supports_png_format() -> None:
    """Support explicit PNG output when requested."""
    pdf_bytes = _make_synthetic_pdf(page_count=1)
    bands = slice_pdf_to_bands(
        pdf_bytes,
        dpi=72,
        bands_per_page=1,
        image_format="png",
    )

    assert len(bands) == 1
    assert bands[0].mime_type == "image/png"
    assert bands[0].image_bytes.startswith(b"\x89PNG")


def test_slice_pdf_validates_inputs_and_corrupt_bytes() -> None:
    """Reject invalid slicing parameters and corrupt PDF payloads."""
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", dpi=50)
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", bands_per_page=0)
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", overlap_ratio=0.6)
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", max_width_px=0)
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", image_format="webp")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", jpeg_quality=0)
    with pytest.raises(ValueError):
        slice_pdf_to_bands(b"%PDF-1.4", jpeg_quality=101)
    with pytest.raises(ParserError):
        diagnose_pdf(b"not a pdf")


def test_slice_pdf_to_bands_clamps_width_with_max_width_px() -> None:
    """Scale down wide pages when `max_width_px` is set."""
    doc = pymupdf.open()
    doc.new_page(width=1219, height=1560)
    try:
        wide_pdf = doc.tobytes()
    finally:
        doc.close()

    bands = slice_pdf_to_bands(wide_pdf, dpi=180, bands_per_page=1, max_width_px=1000)
    assert len(bands) == 1
    assert bands[0].width == 1000


def test_save_and_cleanup_flyer_pdf(tmp_path: Path) -> None:
    """Persist PDFs by SHA-256 and remove expired ones based on retention."""
    sha, saved_path, size = save_flyer_pdf(
        b"%PDF-1.4 sample", tmp_path, supermarket_slug="savegnago"
    )
    assert size == len(b"%PDF-1.4 sample")
    assert saved_path.parent.name == "savegnago"
    assert saved_path.name == f"{sha}.pdf"
    assert cleanup_expired_flyers(tmp_path, retention_days=30, supermarket_slug="savegnago") == 0
