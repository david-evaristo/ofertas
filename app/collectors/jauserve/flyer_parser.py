"""HTML listing parser, PDF storage helpers, and offer conversion for Jaú Serve flyers."""

import hashlib
import html
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse

from app.processing.categories import slugify

_PDF_LINK_RE = re.compile(
    r"<a\b[^>]*href=[\"']([^\"']+\.pdf(?:\?[^\"']*)?)[\"'][^>]*>(.*?)</a>",
    re.IGNORECASE | re.DOTALL,
)
_CARD_TITLE_RE = re.compile(
    r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_FULL_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_SHORT_DATE_RE = re.compile(
    r"(?:ate|até|valido ate|válido até|a)\s+(\d{1,2})/(\d{1,2})\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FlyerListingItem:
    """Metadata for one active flyer discovered on the city listing page."""

    campaign_key: str
    title: str
    pdf_url: str
    html_valid_until: str | None = None


def _clean_text(raw_html: str) -> str:
    """Strip HTML tags, unescape entities, and collapse whitespace."""
    without_tags = _TAG_RE.sub(" ", raw_html)
    unescaped = html.unescape(without_tags)
    return _WHITESPACE_RE.sub(" ", unescaped).strip()


def _parse_br_date_to_iso(day_str: str, month_str: str, year_str: str) -> str | None:
    """Convert day/month/year strings into an ISO YYYY-MM-DD date when valid."""
    day = int(day_str)
    month = int(month_str)
    year = int(year_str)
    if year < 100:
        year += 2000
    try:
        return datetime(year, month, day, tzinfo=UTC).date().isoformat()
    except ValueError:
        return None


def extract_valid_until_from_text(
    text: str,
    *,
    reference_year: int | None = None,
) -> str | None:
    """Extract the expiration date (YYYY-MM-DD) from Brazilian flyer text."""
    full_matches = _FULL_DATE_RE.findall(text)
    if full_matches:
        day, month, year = full_matches[-1]
        return _parse_br_date_to_iso(day, month, year)

    short_matches = _SHORT_DATE_RE.findall(text)
    if short_matches:
        day, month = short_matches[-1]
        year_val = reference_year if reference_year is not None else datetime.now(UTC).year
        return _parse_br_date_to_iso(day, month, str(year_val))

    return None


def _campaign_key_from_pdf_url(pdf_url: str) -> str:
    """Derive a stable campaign slug from a flyer PDF URL."""
    stem = Path(urlparse(pdf_url).path).stem
    key = slugify(stem)
    return key or hashlib.sha1(pdf_url.encode("utf-8")).hexdigest()[:16]


def parse_flyer_listing_html(
    html_text: str,
    *,
    listing_url: str,
    reference_year: int | None = None,
) -> list[FlyerListingItem]:
    """Extract active flyer PDF links, titles, and HTML expiration dates."""
    items: list[FlyerListingItem] = []
    seen_urls: set[str] = set()

    for match in _PDF_LINK_RE.finditer(html_text):
        raw_href = html.unescape(match.group(1)).strip()
        pdf_url = urljoin(listing_url, raw_href)
        if pdf_url in seen_urls:
            continue
        seen_urls.add(pdf_url)

        raw_start = max(0, match.start() - 600)
        prev_end = max(
            html_text.rfind("</article>", 0, match.start()),
            html_text.rfind("</a>", 0, match.start()),
        )
        context_start = max(raw_start, prev_end + 4 if prev_end != -1 else 0)
        raw_end = min(len(html_text), match.end() + 400)
        next_card = html_text.find("</article>", match.end())
        context_end = min(raw_end, next_card) if next_card != -1 else raw_end
        context_html = html_text[context_start:context_end]
        context_text = _clean_text(context_html)

        link_text = _clean_text(match.group(2))
        headings = _CARD_TITLE_RE.findall(html_text[context_start:match.start()])
        heading_text = _clean_text(headings[-1]) if headings else ""

        title = heading_text or (
            link_text
            if link_text and link_text.lower() not in {"baixar", "ver tabloide", "download", "pdf"}
            else Path(urlparse(pdf_url).path).stem.replace("_", " ").replace("-", " ").strip()
        )
        valid_until = extract_valid_until_from_text(
            context_text,
            reference_year=reference_year,
        )
        items.append(
            FlyerListingItem(
                campaign_key=_campaign_key_from_pdf_url(pdf_url),
                title=title or "Tabloide Jau Serve",
                pdf_url=pdf_url,
                html_valid_until=valid_until,
            )
        )

    return items


def save_flyer_pdf(
    pdf_bytes: bytes,
    storage_dir: Path,
    *,
    supermarket_slug: str = "jauserve",
) -> tuple[str, Path, int]:
    """Compute SHA-256 and persist the original flyer PDF to disk idempotently."""
    sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    target_dir = storage_dir / supermarket_slug
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / f"{sha256}.pdf"
    if not target_path.exists():
        target_path.write_bytes(pdf_bytes)
    return sha256, target_path, len(pdf_bytes)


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
