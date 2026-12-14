"""Backfill missing `products.image_url` locally from downloaded flyer PDFs."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from app.config import Settings, get_settings
from app.processing.pdf_image_extractor import (
    PdfImageCandidate,
    PdfTextBlock,
    extract_page_candidates,
    match_product_to_pdf_image,
    save_xobject_png,
)

logger = logging.getLogger(__name__)


@dataclass
class PdfImageBackfillReport:
    """Summary of one local PDF XObject image backfill run."""

    products_checked: int = 0
    pdfs_opened: int = 0
    images_extracted: int = 0
    products_updated: int = 0
    skipped_no_pdf: int = 0
    skipped_no_match: int = 0
    skipped_raster_pages: int = 0
    skipped_raster_pdfs: int = 0
    dry_run: bool = False


def _is_raster_only_page(page: pymupdf.Page, text_blocks: Sequence[PdfTextBlock]) -> bool:
    """Return True when a PDF page has no text blocks and a full-page raster image."""
    if text_blocks:
        return False
    page_area = float(page.rect.width) * float(page.rect.height)
    if page_area <= 0:
        return False
    for info in page.get_image_info(xrefs=False):
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        img_area = max(0.0, float(bbox[2]) - float(bbox[0])) * max(
            0.0, float(bbox[3]) - float(bbox[1])
        )
        if img_area / page_area >= 0.95:
            return True
    return False


def _pdf_sha12(pdf_path: Path, recorded_sha: str | None) -> str:
    """Return a 12-char SHA-256 prefix for `pdf_path`."""
    if recorded_sha and len(recorded_sha.strip()) >= 12:
        return recorded_sha.strip()[:12]
    return hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:12]


def backfill_pdf_images(
    conn: sqlite3.Connection,
    settings: Settings | None = None,
    *,
    supermarkets: Sequence[str] | None = None,
    dry_run: bool = False,
    on_progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> PdfImageBackfillReport:
    """Extract embedded PDF product images as fallback for active products missing `image_url`."""
    cfg = settings or get_settings()
    clean_slugs = [slug.strip() for slug in (supermarkets or ()) if slug and slug.strip()]
    clauses = ["p.image_url IS NULL", "o.channel = 'physical'"]
    params: list[object] = []
    if clean_slugs:
        placeholders = ", ".join("?" for _ in clean_slugs)
        clauses.append(f"s.slug IN ({placeholders})")
        params.extend(clean_slugs)

    rows = conn.execute(
        f"""
        SELECT
            p.id AS product_id,
            s.slug AS supermarket_slug,
            p.name,
            p.brand,
            o.source_url,
            (
                SELECT se.file_path
                FROM scrape_extractions se
                WHERE se.supermarket_id = p.supermarket_id
                  AND se.source_url = o.source_url
                  AND se.file_path IS NOT NULL
                ORDER BY se.id DESC
                LIMIT 1
            ) AS pdf_path,
            (
                SELECT se.payload_sha256
                FROM scrape_extractions se
                WHERE se.supermarket_id = p.supermarket_id
                  AND se.source_url = o.source_url
                  AND se.file_path IS NOT NULL
                ORDER BY se.id DESC
                LIMIT 1
            ) AS pdf_sha256
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        JOIN offers o ON o.product_id = p.id AND o.is_active = 1
        WHERE {' AND '.join(clauses)}
        GROUP BY p.id
        ORDER BY p.id ASC
        """,
        params,
    ).fetchall()

    report = PdfImageBackfillReport(products_checked=len(rows), dry_run=dry_run)
    if not rows:
        return report

    by_pdf: dict[tuple[str, str, str | None], list[sqlite3.Row]] = {}
    for row in rows:
        raw_path = row["pdf_path"]
        if not raw_path:
            report.skipped_no_pdf += 1
            continue
        pdf_file = Path(str(raw_path))
        if not pdf_file.exists():
            report.skipped_no_pdf += 1
            continue
        key = (
            str(row["supermarket_slug"]),
            str(pdf_file),
            str(row["pdf_sha256"]) if row["pdf_sha256"] else None,
        )
        by_pdf.setdefault(key, []).append(row)

    prefix = cfg.flyer_media_url_prefix.rstrip("/")

    for (slug, pdf_path_str, recorded_sha), pdf_rows in by_pdf.items():
        if should_stop is not None and should_stop():
            break
        pdf_path = Path(pdf_path_str)
        sha12 = _pdf_sha12(pdf_path, recorded_sha)
        report.pdfs_opened += 1

        with pymupdf.open(pdf_path) as doc:
            page_cache: dict[
                int, tuple[list[PdfTextBlock], list[PdfImageCandidate]]
            ] = {}
            raster_pages = 0
            for page_idx in range(len(doc)):
                page = doc[page_idx]
                text_blocks, image_candidates = extract_page_candidates(page)
                if _is_raster_only_page(page, text_blocks):
                    raster_pages += 1
                    report.skipped_raster_pages += 1
                    continue
                page_cache[page_idx] = (text_blocks, image_candidates)

            if raster_pages == len(doc):
                report.skipped_raster_pdfs += 1
                report.skipped_no_match += len(pdf_rows)
                continue

            for row in pdf_rows:
                if should_stop is not None and should_stop():
                    break
                matched_candidate: PdfImageCandidate | None = None
                for _page_idx, (text_blocks, image_candidates) in page_cache.items():
                    candidate = match_product_to_pdf_image(
                        name=str(row["name"]),
                        brand=row["brand"],
                        text_blocks=text_blocks,
                        image_candidates=image_candidates,
                    )
                    if candidate is not None:
                        matched_candidate = candidate
                        break

                if matched_candidate is None:
                    report.skipped_no_match += 1
                    continue

                filename = f"{sha12}_{matched_candidate.xref}.png"
                dest_path = cfg.flyer_media_dir / slug / filename
                image_url = f"{prefix}/{slug}/{filename}"

                if not dry_run:
                    existed = dest_path.exists()
                    save_xobject_png(doc, matched_candidate, dest_path)
                    if not existed:
                        report.images_extracted += 1
                    cur = conn.execute(
                        """
                        UPDATE products
                        SET image_url = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                        WHERE id = ? AND image_url IS NULL
                        """,
                        (image_url, int(row["product_id"])),
                    )
                    if cur.rowcount > 0:
                        report.products_updated += 1
                else:
                    report.products_updated += 1

    if not dry_run:
        conn.commit()

    msg = (
        f"PDF image backfill: checked={report.products_checked}, "
        f"pdfs={report.pdfs_opened}, extracted={report.images_extracted}, "
        f"updated={report.products_updated}, no_match={report.skipped_no_match}, "
        f"no_pdf={report.skipped_no_pdf}"
    )
    logger.info("%s", msg)
    if on_progress is not None:
        on_progress(msg)
    return report
