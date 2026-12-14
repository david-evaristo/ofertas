"""PDF diagnostics and overlapping horizontal band slicing via PyMuPDF."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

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
    """Rendered image band of a PDF page ready for multimodal vision extraction."""

    page_number: int
    band_index: int
    image_bytes: bytes
    width: int
    height: int
    mime_type: str = "image/jpeg"
    clip: tuple[float, float, float, float] | None = None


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
    max_width_px: int | None = None,
    image_format: Literal["jpeg", "png"] = "jpeg",
    jpeg_quality: int = 85,
) -> list[PdfBand]:
    """Render each PDF page into overlapping horizontal image bands."""
    if dpi < 72:
        raise ValueError(f"dpi must be >= 72, got {dpi}")
    if bands_per_page < 1:
        raise ValueError(f"bands_per_page must be >= 1, got {bands_per_page}")
    if not 0.0 <= overlap_ratio < 0.5:
        raise ValueError(f"overlap_ratio must be in [0.0, 0.5), got {overlap_ratio}")
    if max_width_px is not None and max_width_px < 1:
        raise ValueError(f"max_width_px must be >= 1, got {max_width_px}")
    normalized_format = image_format.lower().strip()
    if normalized_format == "jpg":
        normalized_format = "jpeg"
    if normalized_format not in {"jpeg", "png"}:
        raise ValueError(f"image_format must be 'jpeg' or 'png', got {image_format!r}")
    if not 1 <= jpeg_quality <= 100:
        raise ValueError(f"jpeg_quality must be in [1, 100], got {jpeg_quality}")

    mime_type = "image/jpeg" if normalized_format == "jpeg" else "image/png"

    doc = _open_pdf(pdf_source)
    base_scale = dpi / 72.0
    bands: list[PdfBand] = []

    try:
        for page_idx, page in enumerate(doc, start=1):
            rect = page.rect
            width = float(rect.width)
            height = float(rect.height)
            scale = base_scale
            if max_width_px is not None and width * scale > max_width_px:
                scale = max_width_px / width
            matrix = pymupdf.Matrix(scale, scale)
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
                if normalized_format == "jpeg":
                    image_bytes = pixmap.tobytes("jpeg", jpg_quality=jpeg_quality)
                else:
                    image_bytes = pixmap.tobytes("png")
                bands.append(
                    PdfBand(
                        page_number=page_idx,
                        band_index=band_idx,
                        image_bytes=image_bytes,
                        width=pixmap.width,
                        height=pixmap.height,
                        mime_type=mime_type,
                        clip=(0.0, y0, width, y1),
                    )
                )
        return bands
    finally:
        doc.close()


def store_flyer_pdf(
    pdf_bytes: bytes,
    storage_dir: Path,
    *,
    supermarket_slug: str = "jauserve",
) -> tuple[str, Path, int, bool]:
    """Compute SHA-256, persist the flyer PDF idempotently, and report cache hit."""
    sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    target_dir = storage_dir / supermarket_slug
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / f"{sha256}.pdf"
    was_cached = target_path.exists()
    if not was_cached:
        target_path.write_bytes(pdf_bytes)
    return sha256, target_path, len(pdf_bytes), was_cached


def save_flyer_pdf(
    pdf_bytes: bytes,
    storage_dir: Path,
    *,
    supermarket_slug: str = "jauserve",
) -> tuple[str, Path, int]:
    """Compute SHA-256 and persist the original flyer PDF to disk idempotently."""
    sha256, target_path, size_bytes, _ = store_flyer_pdf(
        pdf_bytes,
        storage_dir,
        supermarket_slug=supermarket_slug,
    )
    return sha256, target_path, size_bytes


def cleanup_expired_flyers(
    storage_dir: Path,
    retention_days: int,
    *,
    supermarket_slug: str = "jauserve",
    now: datetime | None = None,
) -> int:
    """Delete locally stored flyer PDFs older than `retention_days`."""
    target_dir = storage_dir / supermarket_slug
    if not target_dir.exists():
        return 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    cutoff_ts = cutoff.timestamp()
    removed = 0
    for pdf_path in target_dir.glob("*.pdf"):
        if pdf_path.stat().st_mtime < cutoff_ts:
            pdf_path.unlink()
            removed += 1
    return removed
