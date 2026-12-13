"""PDF diagnostics and overlapping horizontal band slicing via PyMuPDF."""

from dataclasses import dataclass
from pathlib import Path

import pymupdf

from app.domain.exceptions import ParserError


@dataclass(frozen=True)
class PdfDiagnosis:
    """Structural summary of a flyer PDF before rendering."""

    page_count: int
    page_sizes: list[tuple[float, float]]
    total_chars: int
    embedded_images: int


@dataclass(frozen=True)
class PdfBand:
    """Rendered PNG band of a PDF page ready for multimodal vision extraction."""

    page_number: int
    band_index: int
    image_bytes: bytes
    width: int
    height: int
    mime_type: str = "image/png"


def _open_pdf(pdf_source: bytes | Path) -> pymupdf.Document:
    """Open a PDF from raw bytes or a filesystem path."""
    try:
        if isinstance(pdf_source, Path):
            return pymupdf.open(str(pdf_source))
        return pymupdf.open(stream=pdf_source, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 - normalize PyMuPDF errors
        raise ParserError(f"Failed to open PDF: {exc}") from exc


def diagnose_pdf(pdf_source: bytes | Path) -> PdfDiagnosis:
    """Inspect page dimensions, text length, and embedded image count of a PDF."""
    doc = _open_pdf(pdf_source)
    try:
        page_sizes: list[tuple[float, float]] = []
        total_chars = 0
        embedded_images = 0
        for page in doc:
            rect = page.rect
            page_sizes.append((round(float(rect.width), 2), round(float(rect.height), 2)))
            total_chars += len(page.get_text("text").strip())
            embedded_images += len(page.get_images(full=False))
        return PdfDiagnosis(
            page_count=len(doc),
            page_sizes=page_sizes,
            total_chars=total_chars,
            embedded_images=embedded_images,
        )
    finally:
        doc.close()


def slice_pdf_to_bands(
    pdf_source: bytes | Path,
    *,
    dpi: int = 180,
    bands_per_page: int = 3,
    overlap_ratio: float = 0.15,
) -> list[PdfBand]:
    """Render each PDF page into overlapping horizontal PNG bands."""
    if dpi < 72:
        raise ValueError(f"dpi must be >= 72, got {dpi}")
    if bands_per_page < 1:
        raise ValueError(f"bands_per_page must be >= 1, got {bands_per_page}")
    if not 0.0 <= overlap_ratio < 0.5:
        raise ValueError(f"overlap_ratio must be in [0.0, 0.5), got {overlap_ratio}")

    doc = _open_pdf(pdf_source)
    scale = dpi / 72.0
    matrix = pymupdf.Matrix(scale, scale)
    bands: list[PdfBand] = []

    try:
        for page_idx, page in enumerate(doc, start=1):
            rect = page.rect
            width = float(rect.width)
            height = float(rect.height)
            step = height / bands_per_page
            pad = step * overlap_ratio

            for band_idx in range(bands_per_page):
                if bands_per_page == 1:
                    y0, y1 = 0.0, height
                else:
                    y0 = max(0.0, band_idx * step - (pad if band_idx > 0 else 0.0))
                    y1 = min(
                        height,
                        (band_idx + 1) * step + (pad if band_idx < bands_per_page - 1 else 0.0),
                    )
                clip = pymupdf.Rect(0.0, y0, width, y1)
                pixmap = page.get_pixmap(matrix=matrix, clip=clip, alpha=False)
                bands.append(
                    PdfBand(
                        page_number=page_idx,
                        band_index=band_idx,
                        image_bytes=pixmap.tobytes("png"),
                        width=pixmap.width,
                        height=pixmap.height,
                    )
                )
        return bands
    finally:
        doc.close()
