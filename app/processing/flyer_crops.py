"""Product photo cropping from flyer PDFs using normalized band bounding boxes."""

from collections.abc import Sequence
from pathlib import Path

import pymupdf


def crop_flyer_item(
    *,
    pdf_path: Path,
    pdf_sha256: str,
    page_number: int,
    band_index: int,
    item_index: int,
    band_clip: tuple[float, float, float, float] | None,
    image_bbox: Sequence[int] | None,
    media_dir: Path,
    supermarket_slug: str = "jauserve",
    min_side_px: int = 80,
    jpeg_quality: int = 85,
) -> Path | None:
    """Render and save a JPEG product crop from a PDF flyer band idempotently."""
    if band_clip is None or image_bbox is None or len(image_bbox) != 4:
        return None
    if any(isinstance(coord, bool) or not isinstance(coord, int) for coord in image_bbox):
        return None

    x0, y0, x1, y1 = image_bbox
    if not (0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000):
        return None
    area = (x1 - x0) * (y1 - y0)
    if area < 20_000 or area > 900_000:
        return None

    bx0, by0, bx1, by1 = band_clip
    band_width = bx1 - bx0
    band_height = by1 - by0
    if band_width <= 0 or band_height <= 0:
        return None

    sha_prefix = pdf_sha256.strip()[:16]
    if not sha_prefix or not pdf_path.exists():
        return None

    target_dir = media_dir / supermarket_slug
    target_path = target_dir / f"{sha_prefix}_{page_number}_{band_index}_{item_index}.jpg"
    if target_path.exists():
        return target_path

    clip_rect = pymupdf.Rect(
        bx0 + (x0 / 1000.0) * band_width,
        by0 + (y0 / 1000.0) * band_height,
        bx0 + (x1 / 1000.0) * band_width,
        by0 + (y1 / 1000.0) * band_height,
    )

    doc = pymupdf.open(str(pdf_path))
    try:
        if page_number < 1 or page_number > len(doc):
            return None
        page = doc[page_number - 1]
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip_rect, alpha=False)
        if pixmap.width < min_side_px or pixmap.height < min_side_px:
            return None
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(pixmap.tobytes("jpeg", jpg_quality=jpeg_quality))
        return target_path
    finally:
        doc.close()
