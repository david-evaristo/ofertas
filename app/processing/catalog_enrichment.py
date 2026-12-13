"""Deterministic enrichment of physical flyer offers from online catalog metadata."""

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.schemas import RawOffer
from app.processing.normalizer import _normalize_key_part, make_dedup_key

_MEASURE_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(kg|g|mg|ml|l|un|unid|rolos?)\b",
    re.IGNORECASE,
)
_STOP_TOKENS = frozenset(
    {"a", "com", "da", "das", "de", "do", "dos", "e", "em", "o", "para", "sem"}
)


@dataclass(frozen=True)
class CatalogMetadata:
    """Existing online catalog metadata used to enrich physical flyer offers."""

    name: str
    brand: str | None
    dedup_key: str
    ean: str | None
    image_url: str | None


def load_online_catalog_metadata(
    conn: sqlite3.Connection,
    supermarket_id: int,
) -> list[CatalogMetadata]:
    """Load `ean` and `image_url` metadata from online-channel supermarket products."""
    rows = conn.execute(
        """
        SELECT DISTINCT p.name, p.brand, p.dedup_key, p.ean, p.image_url
        FROM products p
        JOIN offers o ON o.product_id = p.id
        WHERE p.supermarket_id = ?
          AND o.channel = 'online'
          AND (p.ean IS NOT NULL OR p.image_url IS NOT NULL)
        """,
        (supermarket_id,),
    ).fetchall()
    return [
        CatalogMetadata(
            name=row["name"],
            brand=row["brand"],
            dedup_key=row["dedup_key"],
            ean=row["ean"],
            image_url=row["image_url"],
        )
        for row in rows
    ]


def _extract_measure(text: str) -> str | None:
    """Extract normalized weight/volume/count measure (e.g. '500g', '1kg', '350ml')."""
    match = _MEASURE_RE.search(text)
    if match is None:
        return None
    amount = match.group(1).replace(",", ".")
    if "." in amount:
        amount = amount.rstrip("0").rstrip(".")
    unit = match.group(2).lower()
    if unit.startswith("unid"):
        unit = "un"
    elif unit.startswith("rolo"):
        unit = "rolos"
    return f"{amount}{unit}"


def _significant_tokens(text: str) -> set[str]:
    """Return normalized non-stopword tokens of length >= 2 for canonical matching."""
    slug = _normalize_key_part(text)
    return {
        token
        for token in slug.split("-")
        if len(token) >= 2 and token not in _STOP_TOKENS
    }


def _find_unique_match(
    offer: RawOffer,
    *,
    by_dedup_key: dict[str, CatalogMetadata],
    by_norm_name: dict[str, list[CatalogMetadata]],
    indexed_catalog: Sequence[tuple[CatalogMetadata, str | None, set[str]]],
) -> CatalogMetadata | None:
    """Return a single unambiguous catalog match for `offer`, or None."""
    dedup_key = make_dedup_key(offer.name, offer.brand, offer.unit)
    exact_dedup = by_dedup_key.get(dedup_key)
    if exact_dedup is not None:
        return exact_dedup

    offer_measure = _extract_measure(f"{offer.name} {offer.unit or ''}")
    norm_name = _normalize_key_part(offer.name)
    name_candidates = by_norm_name.get(norm_name, [])
    if name_candidates:
        same_measure = [
            cand
            for cand in name_candidates
            if offer_measure is None or _extract_measure(cand.name) == offer_measure
        ]
        if len(same_measure) == 1:
            return same_measure[0]

    offer_tokens = _significant_tokens(offer.name)
    if offer.brand:
        offer_tokens = offer_tokens | _significant_tokens(offer.brand)
    if len(offer_tokens) < 2:
        return None

    subset_matches: list[CatalogMetadata] = []
    overlap_matches: list[CatalogMetadata] = []
    for cand, cand_measure, cand_tokens in indexed_catalog:
        if offer_measure is not None and cand_measure != offer_measure:
            continue
        if not cand_tokens:
            continue
        if offer_tokens <= cand_tokens:
            subset_matches.append(cand)
        else:
            intersection = len(offer_tokens & cand_tokens)
            union = len(offer_tokens | cand_tokens)
            if intersection >= 2 and union > 0 and (intersection / union) >= 0.75:
                overlap_matches.append(cand)

    if len(subset_matches) == 1:
        return subset_matches[0]
    if not subset_matches and len(overlap_matches) == 1:
        return overlap_matches[0]
    return None


def enrich_offers_from_online_catalog(
    offers: Sequence[RawOffer],
    catalog: Sequence[CatalogMetadata],
) -> list[RawOffer]:
    """Conservatively enrich missing `ean` and `image_url` from online catalog rows."""
    if not catalog:
        return list(offers)

    by_dedup_key: dict[str, CatalogMetadata] = {entry.dedup_key: entry for entry in catalog}
    by_norm_name: dict[str, list[CatalogMetadata]] = {}
    indexed_catalog: list[tuple[CatalogMetadata, str | None, set[str]]] = []
    for entry in catalog:
        norm_name = _normalize_key_part(entry.name)
        if norm_name:
            by_norm_name.setdefault(norm_name, []).append(entry)
        cand_tokens = _significant_tokens(entry.name)
        if entry.brand:
            cand_tokens = cand_tokens | _significant_tokens(entry.brand)
        indexed_catalog.append((entry, _extract_measure(entry.name), cand_tokens))

    enriched: list[RawOffer] = []
    for offer in offers:
        if offer.ean is not None and offer.image_url is not None:
            enriched.append(offer)
            continue

        match = _find_unique_match(
            offer,
            by_dedup_key=by_dedup_key,
            by_norm_name=by_norm_name,
            indexed_catalog=indexed_catalog,
        )
        if match is None:
            enriched.append(offer)
            continue

        updates: dict[str, str] = {}
        if offer.ean is None and match.ean:
            updates["ean"] = match.ean
        if offer.image_url is None and match.image_url:
            updates["image_url"] = match.image_url
        enriched.append(offer.model_copy(update=updates) if updates else offer)

    return enriched
