"""Deterministic enrichment of flyer offers and products from catalog metadata."""

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from app.domain.schemas import RawOffer
from app.processing.measures import (
    BaseUnit,
    extract_linear_dimensions_cm,
    extract_measure,
    normalize_measure_pair,
)
from app.processing.normalizer import _normalize_key_part, make_dedup_key


def _sanitize_stored_ean(value: str | None) -> str | None:
    """Drop all-zero and restricted internal/variable-weight codes from stored EANs."""
    if not value:
        return None
    digits = "".join(ch for ch in value if ch.isdigit())
    if not digits or set(digits) == {"0"}:
        return None
    if len(digits) == 13 and digits.startswith("2"):
        return None
    if len(digits) == 8 and digits.startswith(("00", "02", "2")):
        return None
    return digits

_MEASURE_RE = re.compile(
    r"(?<![0-9.,])(\d+(?:[.,]\d+)?)\s*(kg|gg?|mg|ml|l|un|unid|rolos?)\b",
    re.IGNORECASE,
)
_COMBINED_MEASURE_TOKEN_RE = re.compile(
    r"^\d+(?:[.,]\d+)?(?:kg|gg?|mg|ml|lt|l|litros?|un|unid|cm)$",
    re.IGNORECASE,
)
_GLUED_MEASURE_SUFFIX_RE = re.compile(
    r"^([a-z]{2,}?)(\d+(?:kg|gg?|mg|ml|lt|l|litros?|cm))$",
    re.IGNORECASE,
)
_FPS_SPACING_RE = re.compile(r"\bfps\s+(\d+)\b", re.IGNORECASE)
_MULTI_OU_RE = re.compile(r"\bou\b", re.IGNORECASE)
_MULTI_SLASH_MEASURE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|g|mg|ml|lt|l|cm|un|unid|unidades?)\s*/\s*\d+",
    re.IGNORECASE,
)
_MULTI_SLASH_WORD_RE = re.compile(
    r"\b[A-Za-zÀ-ÿ]{2,}\s*/\s*[A-Za-zÀ-ÿ]{2,}\b",
)
_CANONICAL_TOKEN_MAP = {
    "panettone": "panetone",
    "aerosol": "aerossol",
}
_STORE_BRAND_TOKENS = frozenset({"savegnago"})
_BULK_WEIGHT_RE = re.compile(
    r"\b(?:kg|100\s*g|a\s+granel|granel)\b",
    re.IGNORECASE,
)
_PERISHABLE_UNBRANDED_CATEGORIES = frozenset(
    {
        "acougue",
        "aves-e-peixes",
        "carnes",
        "frutas",
        "hortifruti",
        "legumes",
        "padaria",
        "peixaria",
        "verduras",
    }
)
_STOP_TOKENS = frozenset(
    {"a", "com", "da", "das", "de", "do", "dos", "e", "em", "o", "para", "sem"}
)
_PACKAGING_NOISE_TOKENS = frozenset(
    {
        "aprox",
        "bandeja",
        "bd",
        "caixa",
        "cartucho",
        "cry",
        "cx",
        "display",
        "dp",
        "emb",
        "embalagem",
        "fd",
        "frasco",
        "galao",
        "garrafa",
        "gr",
        "kg",
        "lata",
        "latinha",
        "ln",
        "lt",
        "ml",
        "pack",
        "pacote",
        "pc",
        "pct",
        "peca",
        "pet",
        "pote",
        "sache",
        "squeeze",
        "tp",
        "tubo",
        "un",
        "und",
        "unid",
        "unidade",
        "unidades",
        "vidro",
        "vp",
    }
)
_MULTI_FLAVOR_TOKENS = frozenset(
    {
        "fragrancias",
        "sabor",
        "sabores",
        "sortido",
        "sortidos",
        "tipos",
        "variados",
        "versoes",
    }
)
_VARIANT_GUARD_TOKENS = frozenset(
    {
        "aerossol",
        "alcool",
        "aparelho",
        "bolinha",
        "branco",
        "brut",
        "campo",
        "carioca",
        "combo",
        "creme",
        "defumada",
        "defumado",
        "descafeinado",
        "desnatado",
        "diet",
        "diurno",
        "extra",
        "forte",
        "gel",
        "gratis",
        "integral",
        "intenso",
        "kit",
        "lactose",
        "light",
        "locao",
        "moscatel",
        "noturno",
        "picante",
        "preto",
        "recheada",
        "recheado",
        "refil",
        "rosa",
        "rose",
        "seco",
        "sem",
        "semidesnatado",
        "spray",
        "suave",
        "tinto",
        "verde",
        "vermelho",
        "voleibol",
        "wok",
        "zero",
    }
)
_PREFERRED_IMAGE_TOKENS = frozenset({"tradicional", "original", "classico", "classica"})
_CURATED_KNOWN_BRANDS: tuple[str, ...] = (
    "Danone",
    "Molico",
    "3 Coracoes",
    "Moving",
    "Verde Campo",
)
_EQUIVALENT_GUARD_GROUPS: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"zero", "alcool"}), frozenset({"zero"})),
)


def _canonicalize_guard_tokens(guard_tokens: set[str]) -> set[str]:
    """Collapse explicitly equivalent variant guard combinations."""
    normalized = set(guard_tokens)
    for source_group, replacement_group in _EQUIVALENT_GUARD_GROUPS:
        if source_group <= normalized:
            normalized = (normalized - source_group) | replacement_group
    return normalized


@dataclass(frozen=True)
class CatalogMetadata:
    """Existing online or reference catalog metadata used to enrich products."""

    name: str
    brand: str | None
    dedup_key: str
    ean: str | None
    image_url: str | None
    supermarket_id: int | None = None
    supermarket_slug: str | None = None
    base_unit: BaseUnit | None = None
    base_quantity: Decimal | None = None


@dataclass(frozen=True)
class CatalogMatchResult:
    """Resolved EAN and/or image URL from deterministic catalog matching."""

    ean: str | None
    image_url: str | None
    match_type: Literal["exact_ean", "strict_ean", "representative_image"]


@dataclass(frozen=True)
class _IndexedCatalogEntry:
    """Pre-tokenized catalog row used for fast deterministic matching."""

    entry: CatalogMetadata
    norm_name: str
    measure: tuple[BaseUnit, Decimal] | None
    linear_dims: tuple[Decimal, ...]
    tokens: set[str]
    guard_tokens: set[str]


@dataclass(frozen=True)
class CatalogIndex:
    """Pre-indexed lookup structures built from `CatalogMetadata` entries."""

    by_ean: dict[str, list[CatalogMetadata]]
    by_dedup_key: dict[str, list[CatalogMetadata]]
    by_norm_name: dict[str, list[_IndexedCatalogEntry]]
    entries: list[_IndexedCatalogEntry]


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


def is_multi_variant_offer(
    name: str,
    unit: str | None = None,
    brand: str | None = None,
) -> bool:
    """Return True when raw offer text represents multiple SKUs/flavors/alternatives."""
    for field in (name, unit, brand):
        if not field:
            continue
        if _MULTI_OU_RE.search(field):
            return True
        if _MULTI_SLASH_MEASURE_RE.search(field) or _MULTI_SLASH_WORD_RE.search(field):
            return True
        if _significant_tokens(field) & _MULTI_FLAVOR_TOKENS:
            return True
    return False


def is_ean_expected(
    name: str,
    brand: str | None = None,
    unit: str | None = None,
    category_name: str | None = None,
) -> bool:
    """Return True when a product is expected to have a commercial GTIN/EAN barcode.

    Branded items sold by weight (e.g. ``Peru temperado Seara kg``) remain
    eligible. Unbranded bulk/perishable items and multi-variant offers return False.
    """
    if is_multi_variant_offer(name, unit, brand):
        return False
    if brand and brand.strip():
        return True
    combined = f"{name} {unit or ''}".strip()
    if _BULK_WEIGHT_RE.search(combined):
        return False
    if category_name:
        cat_slug = _normalize_key_part(category_name)
        if cat_slug in _PERISHABLE_UNBRANDED_CATEGORIES:
            return False
    return True


def _canonicalize_token(token: str) -> str:
    """Apply lightweight canonical spelling normalization to a single token."""
    return _CANONICAL_TOKEN_MAP.get(token, token)


def _significant_tokens(text: str) -> set[str]:
    """Return normalized non-stopword tokens of length >= 2 for canonical matching."""
    prepared = _FPS_SPACING_RE.sub(r"fps\1", text)
    slug = _normalize_key_part(prepared)
    result: set[str] = set()
    for raw_token in slug.split("-"):
        if not raw_token:
            continue
        glued = _GLUED_MEASURE_SUFFIX_RE.match(raw_token)
        token = glued.group(1) if glued else raw_token
        token = _canonicalize_token(token)
        if len(token) >= 2 and token not in _STOP_TOKENS:
            result.add(token)
    return result


def _clean_match_tokens(name: str, brand: str | None = None) -> set[str]:
    """Return significant tokens excluding packaging noise, measures, and bare numbers."""
    tokens = _significant_tokens(name)
    if brand:
        tokens = tokens | _significant_tokens(brand)
    return {
        token
        for token in tokens
        if token not in _PACKAGING_NOISE_TOKENS
        and not token.isdigit()
        and not _COMBINED_MEASURE_TOKEN_RE.match(token)
    }


def extract_brand_tokens(
    brand: str | None,
    *,
    supermarket_slug: str | None = None,
) -> set[str]:
    """Return required brand tokens, dropping store name only when another brand is present."""
    if not brand:
        return set()
    tokens = _clean_match_tokens(brand)
    if not tokens:
        return set()
    store_tokens = set(_STORE_BRAND_TOKENS)
    if supermarket_slug:
        store_tokens.add(_normalize_key_part(supermarket_slug))
    non_store = tokens - store_tokens
    return non_store if non_store else tokens


def linear_dimensions_compatible(
    left: tuple[Decimal, ...],
    right: tuple[Decimal, ...],
) -> bool:
    """Return True when linear dimensions (`cm`) match or are absent on both sides."""
    return left == right


def _resolve_normalized_measure(
    name: str,
    unit: str | None,
    base_unit: BaseUnit | None = None,
    base_quantity: Decimal | None = None,
) -> tuple[BaseUnit, Decimal] | None:
    """Return a `(base_unit, base_quantity)` tuple from explicit fields or text."""
    explicit = normalize_measure_pair(base_unit, base_quantity)
    if explicit is not None:
        return (explicit.base_unit, explicit.base_quantity)
    extracted = extract_measure(name, unit or "")
    if extracted is not None:
        return (extracted.base_unit, extracted.base_quantity)
    return None


def _measures_compatible(
    left: tuple[BaseUnit, Decimal] | None,
    right: tuple[BaseUnit, Decimal] | None,
) -> bool:
    """Return True when both measures are absent or match within 3% tolerance."""
    if left is None or right is None:
        return left is None and right is None
    if left[0] != right[0]:
        return False
    max_qty = max(left[1], right[1])
    if max_qty <= 0:
        return False
    return abs(left[1] - right[1]) <= (max_qty * Decimal("0.03"))


def _same_supermarket(
    entry: CatalogMetadata,
    *,
    supermarket_id: int | None = None,
    supermarket_slug: str | None = None,
) -> bool:
    """Return True when the catalog entry belongs to the target supermarket."""
    if supermarket_slug and entry.supermarket_slug:
        return entry.supermarket_slug == supermarket_slug
    if supermarket_id is not None and entry.supermarket_id is not None:
        return entry.supermarket_id == supermarket_id
    return False


def build_catalog_index(catalog: Sequence[CatalogMetadata]) -> CatalogIndex:
    """Build in-memory lookup indexes over a sequence of `CatalogMetadata`."""
    by_ean: dict[str, list[CatalogMetadata]] = {}
    by_dedup_key: dict[str, list[CatalogMetadata]] = {}
    by_norm_name: dict[str, list[_IndexedCatalogEntry]] = {}
    entries: list[_IndexedCatalogEntry] = []

    for item in catalog:
        if item.ean:
            by_ean.setdefault(item.ean, []).append(item)
        by_dedup_key.setdefault(item.dedup_key, []).append(item)

        norm_name = _normalize_key_part(item.name)
        measure = _resolve_normalized_measure(
            item.name,
            None,
            item.base_unit,
            item.base_quantity,
        )
        linear_dims = extract_linear_dimensions_cm(item.name)
        tokens = _clean_match_tokens(item.name, item.brand)
        indexed = _IndexedCatalogEntry(
            entry=item,
            norm_name=norm_name,
            measure=measure,
            linear_dims=linear_dims,
            tokens=tokens,
            guard_tokens=_canonicalize_guard_tokens(tokens & _VARIANT_GUARD_TOKENS),
        )
        entries.append(indexed)
        if norm_name:
            by_norm_name.setdefault(norm_name, []).append(indexed)

    return CatalogIndex(
        by_ean=by_ean,
        by_dedup_key=by_dedup_key,
        by_norm_name=by_norm_name,
        entries=entries,
    )


def _pick_best_metadata(
    candidates: Sequence[CatalogMetadata],
    *,
    supermarket_id: int | None = None,
    supermarket_slug: str | None = None,
    require_image: bool = False,
) -> CatalogMetadata | None:
    """Select the highest-priority metadata row, preferring the same supermarket."""
    pool = [c for c in candidates if c.image_url] if require_image else list(candidates)
    if not pool:
        return None
    return sorted(
        pool,
        key=lambda item: (
            _same_supermarket(
                item,
                supermarket_id=supermarket_id,
                supermarket_slug=supermarket_slug,
            ),
            bool(item.image_url),
            bool(item.ean),
        ),
        reverse=True,
    )[0]


def resolve_catalog_match(
    *,
    name: str,
    brand: str | None,
    unit: str | None,
    base_unit: BaseUnit | None = None,
    base_quantity: Decimal | None = None,
    existing_ean: str | None = None,
    supermarket_id: int | None = None,
    supermarket_slug: str | None = None,
    index: CatalogIndex,
    allow_representative_image: bool = False,
) -> CatalogMatchResult | None:
    """Resolve EAN and/or image URL across exact EAN, strict match, and image fallback."""
    # Layer 0: Backfill image directly from known EAN.
    if existing_ean:
        ean_hits = index.by_ean.get(existing_ean, [])
        best_img_entry = _pick_best_metadata(
            ean_hits,
            supermarket_id=supermarket_id,
            supermarket_slug=supermarket_slug,
            require_image=True,
        )
        if best_img_entry is not None and best_img_entry.image_url:
            return CatalogMatchResult(
                ean=existing_ean,
                image_url=best_img_entry.image_url,
                match_type="exact_ean",
            )
        return None

    is_multi_variant = is_multi_variant_offer(name, unit, brand)

    # Layer 1A: Exact dedup_key match when all hits share one EAN (or no EAN conflict).
    if not is_multi_variant:
        dedup_key = make_dedup_key(name, brand, unit)
        dedup_hits = index.by_dedup_key.get(dedup_key, [])
        if dedup_hits:
            dedup_eans = {hit.ean for hit in dedup_hits if hit.ean}
            if len(dedup_eans) == 1:
                best = _pick_best_metadata(
                    dedup_hits,
                    supermarket_id=supermarket_id,
                    supermarket_slug=supermarket_slug,
                )
                if best is not None:
                    best_img = _pick_best_metadata(
                        dedup_hits,
                        supermarket_id=supermarket_id,
                        supermarket_slug=supermarket_slug,
                        require_image=True,
                    )
                    return CatalogMatchResult(
                        ean=next(iter(dedup_eans)),
                        image_url=best_img.image_url if best_img else best.image_url,
                        match_type="strict_ean",
                    )

    target_measure = _resolve_normalized_measure(name, unit, base_unit, base_quantity)
    target_linear_dims = extract_linear_dimensions_cm(f"{name} {unit or ''}")
    raw_tokens = _clean_match_tokens(name, brand)
    target_tokens = raw_tokens - _MULTI_FLAVOR_TOKENS
    brand_tokens = extract_brand_tokens(brand, supermarket_slug=supermarket_slug)

    # Layer 1B: Normalized name match with compatible measure.
    if not is_multi_variant:
        norm_name = _normalize_key_part(name)
        name_hits = index.by_norm_name.get(norm_name, [])
        if name_hits:
            compatible = [
                item.entry
                for item in name_hits
                if (target_measure is None or _measures_compatible(target_measure, item.measure))
                and linear_dimensions_compatible(target_linear_dims, item.linear_dims)
            ]
            comp_eans = {entry.ean for entry in compatible if entry.ean}
            if len(comp_eans) == 1:
                best = _pick_best_metadata(
                    compatible,
                    supermarket_id=supermarket_id,
                    supermarket_slug=supermarket_slug,
                )
                best_img = _pick_best_metadata(
                    compatible,
                    supermarket_id=supermarket_id,
                    supermarket_slug=supermarket_slug,
                    require_image=True,
                )
                fallback_img = best.image_url if best else None
                return CatalogMatchResult(
                    ean=next(iter(comp_eans)),
                    image_url=best_img.image_url if best_img else fallback_img,
                    match_type="strict_ean",
                )

    min_tokens = 1 if (target_measure is not None and brand_tokens) else 2
    if len(target_tokens) < min_tokens:
        return None

    target_guards = _canonicalize_guard_tokens(target_tokens & _VARIANT_GUARD_TOKENS)
    scored_candidates: list[tuple[_IndexedCatalogEntry, float, bool, bool]] = []
    for item in index.entries:
        if not _measures_compatible(target_measure, item.measure):
            continue
        if not linear_dimensions_compatible(target_linear_dims, item.linear_dims):
            continue
        if brand_tokens and not (brand_tokens & item.tokens):
            continue
        missing_guards = target_guards - item.guard_tokens
        if missing_guards:
            continue
        extra_guards = bool(item.guard_tokens - target_guards)

        if target_tokens <= item.tokens:
            if len(target_tokens) >= 3:
                union = len(target_tokens | item.tokens)
                if union and (len(target_tokens) / union) < 0.45:
                    continue
            score = 1.0
        else:
            intersection = len(target_tokens & item.tokens)
            union = len(target_tokens | item.tokens)
            if intersection < 2 or union == 0:
                continue
            score = intersection / union
            if score < 0.60:
                continue

        same_sm = _same_supermarket(
            item.entry,
            supermarket_id=supermarket_id,
            supermarket_slug=supermarket_slug,
        )
        scored_candidates.append((item, score, same_sm, extra_guards))

    if not scored_candidates:
        return None

    # Group strict EAN candidates (no extra variant guard, non-multi-flavor).
    strict_ean_candidates = [
        (item, score, same_sm)
        for item, score, same_sm, extra_guards in scored_candidates
        if item.entry.ean and not extra_guards
    ]
    if not is_multi_variant and strict_ean_candidates:
        by_ean: dict[str, tuple[CatalogMetadata, float, bool]] = {}
        for item, score, same_sm in strict_ean_candidates:
            assert item.entry.ean is not None
            prev = by_ean.get(item.entry.ean)
            if prev is None or (score, same_sm, bool(item.entry.image_url)) > (
                prev[1],
                prev[2],
                bool(prev[0].image_url),
            ):
                by_ean[item.entry.ean] = (item.entry, score, same_sm)

        ranked = sorted(
            by_ean.values(),
            key=lambda row: (row[1], row[2], bool(row[0].image_url)),
            reverse=True,
        )
        if len(ranked) == 1 or (ranked[0][1] >= 0.70 and (ranked[0][1] - ranked[1][1]) >= 0.15):
            best_entry = ranked[0][0]
            assert best_entry.ean is not None
            same_ean_imgs = [
                c[0].entry
                for c in strict_ean_candidates
                if c[0].entry.ean == best_entry.ean and c[0].entry.image_url
            ]
            img_entry = _pick_best_metadata(
                same_ean_imgs,
                supermarket_id=supermarket_id,
                supermarket_slug=supermarket_slug,
                require_image=True,
            )
            return CatalogMatchResult(
                ean=best_entry.ean,
                image_url=img_entry.image_url if img_entry else best_entry.image_url,
                match_type="strict_ean",
            )

    # Layer 2: Representative image fallback for branded multi-flavor/line items.
    if allow_representative_image and brand_tokens:
        image_candidates = [
            (item, score, same_sm, extra_guards)
            for item, score, same_sm, extra_guards in scored_candidates
            if item.entry.image_url
        ]
        if image_candidates:
            best_item = sorted(
                image_candidates,
                key=lambda row: (
                    row[1],
                    row[2],
                    not row[3],
                    bool(row[0].tokens & _PREFERRED_IMAGE_TOKENS),
                ),
                reverse=True,
            )[0][0]
            return CatalogMatchResult(
                ean=None,
                image_url=best_item.entry.image_url,
                match_type="representative_image",
            )

    return None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    """Return True if a table exists in the connected SQLite database."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def load_online_catalog_metadata(
    conn: sqlite3.Connection,
    supermarket_id: int | None = None,
    *,
    include_all_supermarkets: bool = False,
) -> list[CatalogMetadata]:
    """Load `ean` and `image_url` metadata from online products and `catalog_reference`."""
    supermarket_slug: str | None = None
    if supermarket_id is not None:
        sm_row = conn.execute(
            "SELECT slug FROM supermarkets WHERE id = ?",
            (supermarket_id,),
        ).fetchone()
        if sm_row is not None:
            supermarket_slug = str(sm_row["slug"])

    if include_all_supermarkets or supermarket_id is None:
        rows = conn.execute(
            """
            SELECT DISTINCT
                p.supermarket_id,
                s.slug AS supermarket_slug,
                p.name,
                p.brand,
                p.dedup_key,
                p.ean,
                p.image_url,
                p.base_unit,
                p.base_quantity
            FROM products p
            JOIN supermarkets s ON s.id = p.supermarket_id
            JOIN offers o ON o.product_id = p.id
            WHERE o.channel = 'online'
              AND (p.ean IS NOT NULL OR p.image_url IS NOT NULL)
            ORDER BY CASE WHEN p.supermarket_id = ? THEN 0 ELSE 1 END, p.id ASC
            """,
            (supermarket_id if supermarket_id is not None else -1,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT DISTINCT
                p.supermarket_id,
                s.slug AS supermarket_slug,
                p.name,
                p.brand,
                p.dedup_key,
                p.ean,
                p.image_url,
                p.base_unit,
                p.base_quantity
            FROM products p
            JOIN supermarkets s ON s.id = p.supermarket_id
            JOIN offers o ON o.product_id = p.id
            WHERE p.supermarket_id = ?
              AND o.channel = 'online'
              AND (p.ean IS NOT NULL OR p.image_url IS NOT NULL)
            """,
            (supermarket_id,),
        ).fetchall()

    results: list[CatalogMetadata] = [
        CatalogMetadata(
            name=str(row["name"]),
            brand=row["brand"],
            dedup_key=str(row["dedup_key"]),
            ean=_sanitize_stored_ean(row["ean"]),
            image_url=row["image_url"],
            supermarket_id=int(row["supermarket_id"]),
            supermarket_slug=str(row["supermarket_slug"]),
            base_unit=row["base_unit"],
            base_quantity=(
                None if row["base_quantity"] is None else Decimal(str(row["base_quantity"]))
            ),
        )
        for row in rows
    ]

    if _table_exists(conn, "catalog_reference"):
        seen_keys = {(item.supermarket_slug, item.dedup_key) for item in results}
        if include_all_supermarkets or supermarket_slug is None:
            ref_rows = conn.execute(
                """
                SELECT supermarket_slug, name, brand, dedup_key, ean, image_url,
                       base_unit, base_quantity
                FROM catalog_reference
                WHERE ean IS NOT NULL OR image_url IS NOT NULL
                ORDER BY CASE WHEN supermarket_slug = ? THEN 0 ELSE 1 END, id ASC
                """,
                (supermarket_slug or "",),
            ).fetchall()
        else:
            ref_rows = conn.execute(
                """
                SELECT supermarket_slug, name, brand, dedup_key, ean, image_url,
                       base_unit, base_quantity
                FROM catalog_reference
                WHERE supermarket_slug = ?
                  AND (ean IS NOT NULL OR image_url IS NOT NULL)
                ORDER BY id ASC
                """,
                (supermarket_slug,),
            ).fetchall()

        for row in ref_rows:
            key = (str(row["supermarket_slug"]), str(row["dedup_key"]))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            results.append(
                CatalogMetadata(
                    name=str(row["name"]),
                    brand=row["brand"],
                    dedup_key=str(row["dedup_key"]),
                    ean=_sanitize_stored_ean(row["ean"]),
                    image_url=row["image_url"],
                    supermarket_slug=str(row["supermarket_slug"]),
                    base_unit=row["base_unit"],
                    base_quantity=(
                        None
                        if row["base_quantity"] is None
                        else Decimal(str(row["base_quantity"]))
                    ),
                )
            )

    return results


def _find_unique_match(
    offer: RawOffer,
    *,
    index: CatalogIndex,
) -> CatalogMetadata | None:
    """Return a single unambiguous strict catalog match for `offer`, or None."""
    result = resolve_catalog_match(
        name=offer.name,
        brand=offer.brand,
        unit=offer.unit,
        supermarket_slug=offer.supermarket_slug,
        index=index,
        allow_representative_image=False,
    )
    if result is None:
        return None
    return CatalogMetadata(
        name=offer.name,
        brand=offer.brand,
        dedup_key=make_dedup_key(offer.name, offer.brand, offer.unit),
        ean=result.ean,
        image_url=result.image_url,
        supermarket_slug=offer.supermarket_slug,
    )


def recover_brand_from_known_brands(
    name: str,
    known_brands: Sequence[str],
) -> str | None:
    """Recover a brand from `name` only when a single known brand matches whole words."""
    norm_name = _normalize_key_part(name)
    if not norm_name:
        return None
    padded_name = f"-{norm_name}-"

    matched_by_norm: dict[str, str] = {}
    for raw_brand in known_brands:
        cleaned = raw_brand.strip()
        norm_brand = _normalize_key_part(cleaned)
        if len(norm_brand) < 2:
            continue
        if f"-{norm_brand}-" in padded_name and norm_brand not in matched_by_norm:
            matched_by_norm[norm_brand] = cleaned

    if not matched_by_norm:
        return None

    ordered = sorted(matched_by_norm.keys(), key=len, reverse=True)
    maximal: list[str] = []
    for candidate in ordered:
        if any(f"-{candidate}-" in f"-{longer}-" for longer in maximal):
            continue
        maximal.append(candidate)

    if len(maximal) != 1:
        return None
    return matched_by_norm[maximal[0]]


def load_known_brands(
    conn: sqlite3.Connection,
    supermarket_id: int | None = None,
) -> list[str]:
    """Load distinct known brands from catalog tables plus curated fallback brands."""
    seen: dict[str, str] = {}

    def _add(raw_brand: str | None) -> None:
        if not raw_brand:
            return
        cleaned = raw_brand.strip()
        norm = _normalize_key_part(cleaned)
        if len(norm) >= 2 and norm not in seen:
            seen[norm] = cleaned

    if supermarket_id is not None:
        product_rows = conn.execute(
            """
            SELECT DISTINCT p.brand
            FROM products p
            WHERE p.brand IS NOT NULL AND TRIM(p.brand) != ''
              AND (
                  p.supermarket_id = ?
                  OR EXISTS (
                      SELECT 1 FROM offers o
                      WHERE o.product_id = p.id AND o.channel = 'online'
                  )
              )
            """,
            (supermarket_id,),
        ).fetchall()
    else:
        product_rows = conn.execute(
            """
            SELECT DISTINCT brand
            FROM products
            WHERE brand IS NOT NULL AND TRIM(brand) != ''
            """
        ).fetchall()

    for row in product_rows:
        _add(row["brand"])

    ref_rows = conn.execute(
        """
        SELECT DISTINCT brand
        FROM catalog_reference
        WHERE brand IS NOT NULL AND TRIM(brand) != ''
        """
    ).fetchall()
    for row in ref_rows:
        _add(row["brand"])

    for curated in _CURATED_KNOWN_BRANDS:
        _add(curated)

    return list(seen.values())


def recover_missing_brands(
    offers: Sequence[RawOffer],
    known_brands: Sequence[str],
) -> tuple[list[RawOffer], int]:
    """Fill missing `RawOffer.brand` deterministically without overwriting existing brands."""
    if not known_brands:
        return list(offers), 0

    recovered_count = 0
    updated_offers: list[RawOffer] = []
    for offer in offers:
        if offer.brand and offer.brand.strip():
            updated_offers.append(offer)
            continue
        recovered = recover_brand_from_known_brands(offer.name, known_brands)
        if recovered:
            recovered_count += 1
            updated_offers.append(offer.model_copy(update={"brand": recovered}))
        else:
            updated_offers.append(offer)
    return updated_offers, recovered_count


def enrich_offers_from_online_catalog(
    offers: Sequence[RawOffer],
    catalog: Sequence[CatalogMetadata],
) -> list[RawOffer]:
    """Conservatively enrich missing `ean` and `image_url` from online catalog rows."""
    if not catalog:
        return list(offers)

    index = build_catalog_index(catalog)
    enriched: list[RawOffer] = []
    for offer in offers:
        if offer.ean is not None and offer.image_url is not None:
            enriched.append(offer)
            continue

        result = resolve_catalog_match(
            name=offer.name,
            brand=offer.brand,
            unit=offer.unit,
            existing_ean=offer.ean,
            supermarket_slug=offer.supermarket_slug,
            index=index,
            allow_representative_image=False,
        )
        if result is None:
            enriched.append(offer)
            continue

        updates: dict[str, str] = {}
        if offer.ean is None and result.ean:
            updates["ean"] = result.ean
        if offer.image_url is None and result.image_url:
            updates["image_url"] = result.image_url
        enriched.append(offer.model_copy(update=updates) if updates else offer)

    return enriched


def enrich_missing_eans_in_db(
    conn: sqlite3.Connection,
    *,
    supermarket_slugs: Sequence[str] | None = None,
) -> int:
    """Backfill missing `products.ean` from known EAN-bearing products across supermarkets."""
    catalog = load_online_catalog_metadata(conn, include_all_supermarkets=True)
    known_product_rows = conn.execute(
        """
        SELECT DISTINCT p.supermarket_id, s.slug AS supermarket_slug, p.name, p.brand,
               p.dedup_key, p.ean, p.image_url, p.base_unit, p.base_quantity
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE p.ean IS NOT NULL
        ORDER BY p.id ASC
        """
    ).fetchall()
    seen_keys = {(item.supermarket_slug, item.dedup_key) for item in catalog}
    for row in known_product_rows:
        key = (str(row["supermarket_slug"]), str(row["dedup_key"]))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        catalog.append(
            CatalogMetadata(
                name=str(row["name"]),
                brand=row["brand"],
                dedup_key=str(row["dedup_key"]),
                ean=_sanitize_stored_ean(row["ean"]),
                image_url=row["image_url"],
                supermarket_id=int(row["supermarket_id"]),
                supermarket_slug=str(row["supermarket_slug"]),
                base_unit=row["base_unit"],
                base_quantity=(
                    None if row["base_quantity"] is None else Decimal(str(row["base_quantity"]))
                ),
            )
        )
    if not catalog:
        return 0

    index = build_catalog_index(catalog)
    clean_slugs = [slug.strip() for slug in (supermarket_slugs or ()) if slug and slug.strip()]
    slug_filter = ""
    params: list[object] = []
    if clean_slugs:
        placeholders = ", ".join("?" for _ in clean_slugs)
        slug_filter = f"AND s.slug IN ({placeholders})"
        params.extend(clean_slugs)

    missing_rows = conn.execute(
        f"""
        SELECT p.id, p.supermarket_id, s.slug AS supermarket_slug, p.name, p.brand, p.unit,
               p.base_unit, p.base_quantity
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE p.ean IS NULL
          {slug_filter}
        """,
        params,
    ).fetchall()

    updated = 0
    for row in missing_rows:
        result = resolve_catalog_match(
            name=str(row["name"]),
            brand=row["brand"],
            unit=row["unit"],
            base_unit=row["base_unit"],
            base_quantity=(
                None if row["base_quantity"] is None else Decimal(str(row["base_quantity"]))
            ),
            supermarket_id=int(row["supermarket_id"]),
            supermarket_slug=str(row["supermarket_slug"]),
            index=index,
            allow_representative_image=False,
        )
        if result is not None and result.ean:
            conn.execute("UPDATE products SET ean = ? WHERE id = ?", (result.ean, row["id"]))
            updated += 1
    return updated
