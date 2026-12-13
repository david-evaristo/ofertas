"""Deterministic extraction of embedded product XObject images from flyer PDFs."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from app.processing.catalog_enrichment import _VARIANT_GUARD_TOKENS, _clean_match_tokens


@dataclass(frozen=True)
class PdfTextBlock:
    """Selectable text block with coordinates extracted from a PDF page."""

    bbox: tuple[float, float, float, float]
    text: str
    tokens: frozenset[str]
    guard_tokens: frozenset[str]


@dataclass(frozen=True)
class PdfImageCandidate:
    """Embedded non-background image placement on a PDF page."""

    xref: int
    smask: int
    bbox: tuple[float, float, float, float]
    width: int
    height: int


def extract_page_candidates(
    page: pymupdf.Page,
) -> tuple[list[PdfTextBlock], list[PdfImageCandidate]]:
    """Extract selectable text blocks and non-background product image candidates."""
    page_w = float(page.rect.width)
    page_h = float(page.rect.height)

    text_blocks: list[PdfTextBlock] = []
    for raw_block in page.get_text("blocks"):
        if len(raw_block) < 5:
            continue
        text = str(raw_block[4]).strip()
        if not text:
            continue
        tokens = frozenset(_clean_match_tokens(text))
        if not tokens:
            continue
        bbox = (
            float(raw_block[0]),
            float(raw_block[1]),
            float(raw_block[2]),
            float(raw_block[3]),
        )
        text_blocks.append(
            PdfTextBlock(
                bbox=bbox,
                text=text,
                tokens=tokens,
                guard_tokens=frozenset(tokens & _VARIANT_GUARD_TOKENS),
            )
        )

    image_candidates: list[PdfImageCandidate] = []
    for info in page.get_image_info(xrefs=True):
        xref = int(info.get("xref") or 0)
        if xref <= 0:
            continue
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        if width < 50 or height < 50:
            continue
        bbox_raw = info.get("bbox")
        if not bbox_raw or len(bbox_raw) != 4:
            continue
        x0, y0, x1, y1 = (float(v) for v in bbox_raw)
        bw = x1 - x0
        bh = y1 - y0
        if bw <= 0 or bh <= 0:
            continue
        if bw >= page_w * 0.7 or bh >= page_h * 0.7:
            continue
        if (width / height) > 4.5 or (bw / bh) > 4.5:
            continue
        image_candidates.append(
            PdfImageCandidate(
                xref=xref,
                smask=int(info.get("smask") or 0),
                bbox=(x0, y0, x1, y1),
                width=width,
                height=height,
            )
        )

    return text_blocks, image_candidates


def match_product_to_pdf_image(
    *,
    name: str,
    brand: str | None,
    text_blocks: Sequence[PdfTextBlock],
    image_candidates: Sequence[PdfImageCandidate],
) -> PdfImageCandidate | None:
    """Match a product to its closest embedded PDF image via its text block."""
    target_tokens = _clean_match_tokens(name, brand)
    if not target_tokens or not text_blocks or not image_candidates:
        return None
    target_guards = target_tokens & _VARIANT_GUARD_TOKENS

    best_block: PdfTextBlock | None = None
    best_score: tuple[float, float] = (0.0, 0.0)
    min_overlap = 1 if len(target_tokens) == 1 else 2

    for block in text_blocks:
        if target_guards and block.guard_tokens and not target_guards.issubset(block.guard_tokens):
            continue
        overlap = len(target_tokens & block.tokens)
        if overlap < min_overlap:
            continue
        coverage = overlap / len(target_tokens)
        if len(target_tokens) >= 2 and coverage < 0.50:
            continue
        if len(target_tokens) == 1 and (overlap / len(block.tokens)) < 0.35:
            continue
        jaccard = overlap / len(target_tokens | block.tokens)
        score = (round(coverage, 4), round(jaccard, 4))
        if score > best_score:
            best_score = score
            best_block = block

    if best_block is None:
        return None

    tx0, ty0, tx1, ty1 = best_block.bbox
    tcx = (tx0 + tx1) / 2.0
    best_image: PdfImageCandidate | None = None
    best_dist = float("inf")

    for candidate in image_candidates:
        ix0, iy0, ix1, _iy1 = candidate.bbox
        icx = (ix0 + ix1) / 2.0
        if abs(icx - tcx) > 105.0:
            continue
        if iy0 < ty0 - 20.0 or (iy0 - ty1) > 140.0:
            continue
        dist = math.hypot(icx - tcx, max(0.0, iy0 - ty1))
        if dist < best_dist:
            best_dist = dist
            best_image = candidate

    return best_image


def save_xobject_png(
    doc: pymupdf.Document,
    candidate: PdfImageCandidate,
    dest_path: Path,
) -> Path:
    """Export an embedded PDF XObject (with optional SMask) as a clean PNG."""
    if dest_path.exists():
        return dest_path
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    pix = pymupdf.Pixmap(doc, candidate.xref)
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if candidate.smask > 0:
        mask = pymupdf.Pixmap(doc, candidate.smask)
        if mask.width == pix.width and mask.height == pix.height:
            pix = pymupdf.Pixmap(pix, mask)
    pix.save(str(dest_path))
    return dest_path
