"""Offline product normalization and cross-supermarket comparison grouping."""

import asyncio
import logging
import sqlite3
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from app.config import Settings, get_settings
from app.processing.catalog_enrichment import enrich_missing_eans_in_db
from app.processing.normalizer import _normalize_key_part
from app.processing.product_normalizer import (
    GeminiProductNormalizer,
    NormalizedProductItem,
    ProductNormalizerProtocol,
    ProductToNormalize,
    compute_source_hash,
    normalize_product_deterministic,
)

logger = logging.getLogger(__name__)

MatchLevel = Literal["exact", "same_brand", "equivalent"]
ALL_MATCH_LEVELS: tuple[MatchLevel, ...] = ("exact", "same_brand", "equivalent")


@dataclass(frozen=True)
class ActiveProductRow:
    """Active product row loaded from SQLite for matching."""

    product_id: int
    supermarket_id: int
    supermarket_slug: str
    ean: str | None
    name: str
    brand: str | None
    unit: str
    category_name: str | None


@dataclass(frozen=True)
class GroupPreview:
    """Summary of one built comparison group for reporting and dry-run output."""

    group_key: str
    match_level: str
    match_source: str
    display_name: str
    canonical_item: str | None
    canonical_brand: str | None
    canonical_category: str | None
    base_unit: str | None
    match_score: float
    member_ids: tuple[int, ...]
    member_names: tuple[str, ...] = ()


@dataclass
class MatchReport:
    """Operational summary returned by `rebuild_comparisons`."""

    products_total: int = 0
    eans_backfilled: int = 0
    cache_hits: int = 0
    llm_normalized: int = 0
    deterministic_normalized: int = 0
    exact_groups: int = 0
    same_brand_groups: int = 0
    equivalent_groups: int = 0
    dry_run: bool = False
    previews: list[GroupPreview] = field(default_factory=list)


def _load_active_products(
    conn: sqlite3.Connection,
    *,
    supermarket_slugs: Sequence[str] | None = None,
) -> list[ActiveProductRow]:
    """Load distinct products that currently have at least one active offer."""
    clean_slugs = [slug.strip() for slug in (supermarket_slugs or ()) if slug and slug.strip()]
    slug_filter = ""
    params: list[object] = []
    if clean_slugs:
        placeholders = ", ".join("?" for _ in clean_slugs)
        slug_filter = f"WHERE s.slug IN ({placeholders})"
        params.extend(clean_slugs)

    rows = conn.execute(
        f"""
        SELECT DISTINCT
            p.id AS product_id,
            p.supermarket_id,
            s.slug AS supermarket_slug,
            p.ean,
            p.name,
            p.brand,
            p.unit,
            c.name AS category_name
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        JOIN offers o ON o.product_id = p.id AND o.is_active = 1
        LEFT JOIN categories c ON c.id = p.category_id
        {slug_filter}
        ORDER BY p.id ASC
        """,
        params,
    ).fetchall()
    return [
        ActiveProductRow(
            product_id=int(row["product_id"]),
            supermarket_id=int(row["supermarket_id"]),
            supermarket_slug=str(row["supermarket_slug"]),
            ean=row["ean"],
            name=str(row["name"]),
            brand=row["brand"],
            unit=str(row["unit"]),
            category_name=row["category_name"],
        )
        for row in rows
    ]


def _load_cached_normalizations(
    conn: sqlite3.Connection,
    prompt_version: str,
) -> dict[int, tuple[str, NormalizedProductItem]]:
    """Load cached product normalizations keyed by `product_id`."""
    rows = conn.execute(
        """
        SELECT
            product_id,
            source_hash,
            canonical_item,
            canonical_label,
            canonical_brand,
            canonical_variant,
            canonical_category,
            base_unit,
            base_quantity,
            confidence
        FROM product_normalizations
        WHERE prompt_version = ?
        """,
        (prompt_version,),
    ).fetchall()
    cached: dict[int, tuple[str, NormalizedProductItem]] = {}
    for row in rows:
        cached[int(row["product_id"])] = (
            str(row["source_hash"]),
            NormalizedProductItem(
                product_id=int(row["product_id"]),
                canonical_item=str(row["canonical_item"]),
                canonical_label=str(row["canonical_label"]),
                canonical_brand=row["canonical_brand"],
                canonical_variant=row["canonical_variant"],
                canonical_category=row["canonical_category"],
                base_unit=row["base_unit"],
                base_quantity=row["base_quantity"],
                confidence=float(row["confidence"]),
            ),
        )
    return cached


def _upsert_normalizations(
    conn: sqlite3.Connection,
    entries: Sequence[tuple[str, NormalizedProductItem, str | None, str]],
) -> None:
    """Persist product normalization rows into `product_normalizations`."""
    conn.executemany(
        """
        INSERT INTO product_normalizations (
            product_id,
            source_hash,
            canonical_item,
            canonical_label,
            canonical_brand,
            canonical_variant,
            canonical_category,
            base_unit,
            base_quantity,
            confidence,
            model_name,
            prompt_version,
            normalized_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        ON CONFLICT(product_id) DO UPDATE SET
            source_hash = excluded.source_hash,
            canonical_item = excluded.canonical_item,
            canonical_label = excluded.canonical_label,
            canonical_brand = excluded.canonical_brand,
            canonical_variant = excluded.canonical_variant,
            canonical_category = excluded.canonical_category,
            base_unit = excluded.base_unit,
            base_quantity = excluded.base_quantity,
            confidence = excluded.confidence,
            model_name = excluded.model_name,
            prompt_version = excluded.prompt_version,
            normalized_at = excluded.normalized_at
        """,
        [
            (
                item.product_id,
                source_hash,
                item.canonical_item,
                item.canonical_label,
                item.canonical_brand,
                item.canonical_variant,
                item.canonical_category,
                item.base_unit,
                item.base_quantity,
                item.confidence,
                model_name,
                prompt_version,
            )
            for source_hash, item, model_name, prompt_version in entries
        ],
    )


def _qty_key(value: float | None) -> str | None:
    """Format a positive quantity consistently for exact group keys."""
    if value is None or value <= 0:
        return None
    normalized = Decimal(str(value)).quantize(Decimal("0.001")).normalize()
    return format(normalized, "f")


def _build_groups(
    products: Sequence[ActiveProductRow],
    normalizations: dict[int, NormalizedProductItem],
    *,
    min_confidence: float,
    levels: Collection[MatchLevel] = ALL_MATCH_LEVELS,
) -> list[GroupPreview]:
    """Build `exact`, `same_brand`, and `equivalent` comparison groups."""
    enabled_levels = set(levels)
    by_id = {p.product_id: p for p in products}
    groups: list[GroupPreview] = []
    seen_member_sets: set[frozenset[int]] = set()
    ean_grouped_ids: set[int] = set()

    if "exact" in enabled_levels:
        # 1a. Exact by EAN
        by_ean: dict[str, list[ActiveProductRow]] = defaultdict(list)
        for prod in products:
            if prod.ean:
                by_ean[prod.ean].append(prod)

        for ean, members in sorted(by_ean.items()):
            if len({m.supermarket_id for m in members}) < 2:
                continue
            member_ids = tuple(sorted(m.product_id for m in members))
            ean_grouped_ids.update(member_ids)
            seen_member_sets.add(frozenset(member_ids))
            first_norm = normalizations.get(member_ids[0])
            display_name = members[0].name
            groups.append(
                GroupPreview(
                    group_key=f"exact:ean:{ean}",
                    match_level="exact",
                    match_source="ean",
                    display_name=display_name,
                    canonical_item=first_norm.canonical_item if first_norm else None,
                    canonical_brand=first_norm.canonical_brand if first_norm else members[0].brand,
                    canonical_category=first_norm.canonical_category if first_norm else None,
                    base_unit=first_norm.base_unit if first_norm else None,
                    match_score=1.0,
                    member_ids=member_ids,
                    member_names=tuple(by_id[pid].name for pid in member_ids),
                )
            )

        # 1b. Exact by canonical signature (brand + item + variant + exact measure)
        by_exact_sig: dict[tuple[str, str, str, str, str], list[ActiveProductRow]] = defaultdict(
            list
        )
        for prod in products:
            if prod.product_id in ean_grouped_ids:
                continue
            norm = normalizations.get(prod.product_id)
            if norm is None or norm.confidence < min_confidence:
                continue
            brand_slug = _normalize_key_part(norm.canonical_brand)
            qty_str = _qty_key(norm.base_quantity)
            if not brand_slug or not norm.base_unit or not qty_str:
                continue
            variant_slug = _normalize_key_part(norm.canonical_variant)
            sig = (brand_slug, norm.canonical_item, variant_slug, norm.base_unit, qty_str)
            by_exact_sig[sig].append(prod)

        for (brand_slug, item_slug, variant_slug, base_unit, qty_str), members in sorted(
            by_exact_sig.items()
        ):
            if len({m.supermarket_id for m in members}) < 2:
                continue
            distinct_eans = {m.ean for m in members if m.ean}
            if len(distinct_eans) > 1:
                continue
            member_ids = tuple(sorted(m.product_id for m in members))
            member_set = frozenset(member_ids)
            if member_set in seen_member_sets:
                continue
            seen_member_sets.add(member_set)
            norms = [normalizations[pid] for pid in member_ids]
            score = min(n.confidence for n in norms)
            groups.append(
                GroupPreview(
                    group_key=(
                        f"exact:canonical:{brand_slug}:{item_slug}:"
                        f"{variant_slug}:{base_unit}:{qty_str}"
                    ),
                    match_level="exact",
                    match_source="canonical",
                    display_name=members[0].name,
                    canonical_item=item_slug,
                    canonical_brand=norms[0].canonical_brand,
                    canonical_category=norms[0].canonical_category,
                    base_unit=base_unit,
                    match_score=score,
                    member_ids=member_ids,
                    member_names=tuple(by_id[pid].name for pid in member_ids),
                )
            )

    if "same_brand" in enabled_levels:
        # 2. Same brand + canonical_item + base_unit (different sizes/variants)
        by_brand_item: dict[tuple[str, str, str], list[ActiveProductRow]] = defaultdict(list)
        for prod in products:
            norm = normalizations.get(prod.product_id)
            if norm is None or norm.confidence < min_confidence:
                continue
            brand_slug = _normalize_key_part(norm.canonical_brand)
            if not brand_slug or not norm.base_unit:
                continue
            by_brand_item[(brand_slug, norm.canonical_item, norm.base_unit)].append(prod)

        for (brand_slug, item_slug, base_unit), members in sorted(by_brand_item.items()):
            if len({m.supermarket_id for m in members}) < 2:
                continue
            member_ids = tuple(sorted(m.product_id for m in members))
            member_set = frozenset(member_ids)
            if member_set in seen_member_sets:
                continue
            seen_member_sets.add(member_set)
            norms = [normalizations[pid] for pid in member_ids]
            score = min(n.confidence for n in norms)
            brand_label = norms[0].canonical_brand or brand_slug
            groups.append(
                GroupPreview(
                    group_key=f"same_brand:{brand_slug}:{item_slug}:{base_unit}",
                    match_level="same_brand",
                    match_source="canonical",
                    display_name=f"{norms[0].canonical_label} ({brand_label})",
                    canonical_item=item_slug,
                    canonical_brand=norms[0].canonical_brand,
                    canonical_category=norms[0].canonical_category,
                    base_unit=base_unit,
                    match_score=score,
                    member_ids=member_ids,
                    member_names=tuple(by_id[pid].name for pid in member_ids),
                )
            )

    if "equivalent" in enabled_levels:
        # 3. Equivalent (canonical_item + base_unit across brands)
        by_equiv: dict[tuple[str, str], list[ActiveProductRow]] = defaultdict(list)
        for prod in products:
            norm = normalizations.get(prod.product_id)
            if norm is None or norm.confidence < min_confidence:
                continue
            if not norm.base_unit:
                continue
            by_equiv[(norm.canonical_item, norm.base_unit)].append(prod)

        for (item_slug, base_unit), members in sorted(by_equiv.items()):
            if len({m.supermarket_id for m in members}) < 2:
                continue
            member_ids = tuple(sorted(m.product_id for m in members))
            member_set = frozenset(member_ids)
            if member_set in seen_member_sets:
                continue
            seen_member_sets.add(member_set)
            norms = [normalizations[pid] for pid in member_ids]
            score = min(n.confidence for n in norms)
            groups.append(
                GroupPreview(
                    group_key=f"equivalent:{item_slug}:{base_unit}",
                    match_level="equivalent",
                    match_source="canonical",
                    display_name=norms[0].canonical_label,
                    canonical_item=item_slug,
                    canonical_brand=None,
                    canonical_category=norms[0].canonical_category,
                    base_unit=base_unit,
                    match_score=score,
                    member_ids=member_ids,
                    member_names=tuple(by_id[pid].name for pid in member_ids),
                )
            )

    return groups


def _persist_groups(conn: sqlite3.Connection, groups: Sequence[GroupPreview]) -> None:
    """Replace materialized `comparison_groups` and `comparison_group_members`."""
    conn.execute("DELETE FROM comparison_group_members")
    conn.execute("DELETE FROM comparison_groups")

    for group in groups:
        cursor = conn.execute(
            """
            INSERT INTO comparison_groups (
                group_key,
                match_level,
                match_source,
                display_name,
                canonical_item,
                canonical_brand,
                canonical_category,
                base_unit,
                match_score
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                group.group_key,
                group.match_level,
                group.match_source,
                group.display_name,
                group.canonical_item,
                group.canonical_brand,
                group.canonical_category,
                group.base_unit,
                group.match_score,
            ),
        )
        group_id = int(cursor.lastrowid)
        conn.executemany(
            """
            INSERT INTO comparison_group_members (group_id, product_id, member_score)
            VALUES (?, ?, ?)
            """,
            [(group_id, pid, group.match_score) for pid in group.member_ids],
        )


def rebuild_comparisons(
    conn: sqlite3.Connection,
    settings: Settings | None = None,
    *,
    use_llm: bool = True,
    dry_run: bool = False,
    enrich_ean: bool = True,
    normalize: bool = True,
    build_groups: bool = True,
    levels: Sequence[MatchLevel] | None = None,
    supermarkets: Sequence[str] | None = None,
    normalizer: ProductNormalizerProtocol | None = None,
) -> MatchReport:
    """Enrich missing EANs, normalize active products, and build comparison groups."""
    cfg = settings or get_settings()
    report = MatchReport(dry_run=dry_run)
    clean_supermarkets = [
        slug.strip() for slug in (supermarkets or ()) if slug and slug.strip()
    ] or None

    if enrich_ean and not dry_run:
        report.eans_backfilled = enrich_missing_eans_in_db(
            conn,
            supermarket_slugs=clean_supermarkets,
        )

    if not normalize and not build_groups:
        if not dry_run:
            conn.commit()
        return report

    products = _load_active_products(conn, supermarket_slugs=clean_supermarkets)
    report.products_total = len(products)
    if not products:
        if build_groups and not dry_run:
            _persist_groups(conn, [])
            conn.commit()
        elif not dry_run:
            conn.commit()
        return report

    prompt_version = (
        normalizer.prompt_version if normalizer is not None else cfg.matching_prompt_version
    )
    cached = _load_cached_normalizations(conn, prompt_version)

    normalizations: dict[int, NormalizedProductItem] = {}
    pending: list[tuple[str, ProductToNormalize]] = []

    for prod in products:
        to_norm = ProductToNormalize(
            product_id=prod.product_id,
            name=prod.name,
            brand=prod.brand,
            unit=prod.unit,
            category_name=prod.category_name,
        )
        source_hash = compute_source_hash(to_norm)
        cached_entry = cached.get(prod.product_id)
        if cached_entry is not None and cached_entry[0] == source_hash:
            normalizations[prod.product_id] = cached_entry[1]
            report.cache_hits += 1
        elif normalize:
            pending.append((source_hash, to_norm))
        else:
            normalizations[prod.product_id] = normalize_product_deterministic(to_norm)

    new_entries: list[tuple[str, NormalizedProductItem, str | None, str]] = []
    if normalize and pending:
        active_normalizer = normalizer
        if active_normalizer is None and use_llm and cfg.flyer_llm_api_key:
            active_normalizer = GeminiProductNormalizer(
                api_key=cfg.flyer_llm_api_key,
                model_name=cfg.matching_llm_model,
                prompt_version=cfg.matching_prompt_version,
                timeout_seconds=cfg.flyer_llm_timeout_seconds,
                max_retries=cfg.flyer_llm_max_retries,
                thinking_level=cfg.flyer_llm_thinking_level,
            )

        if active_normalizer is not None and use_llm:
            batch_size = max(1, cfg.matching_batch_size)
            for idx in range(0, len(pending), batch_size):
                chunk = pending[idx : idx + batch_size]
                items = asyncio.run(active_normalizer.normalize_batch([p for _, p in chunk]))
                by_id = {item.product_id: item for item in items}
                for source_hash, prod_input in chunk:
                    norm_item = by_id.get(prod_input.product_id) or normalize_product_deterministic(
                        prod_input
                    )
                    normalizations[prod_input.product_id] = norm_item
                    new_entries.append(
                        (
                            source_hash,
                            norm_item,
                            active_normalizer.model_name,
                            active_normalizer.prompt_version,
                        )
                    )
                    report.llm_normalized += 1
        else:
            for source_hash, prod_input in pending:
                norm_item = normalize_product_deterministic(prod_input)
                normalizations[prod_input.product_id] = norm_item
                new_entries.append((source_hash, norm_item, "deterministic", prompt_version))
                report.deterministic_normalized += 1

    if not dry_run and new_entries:
        _upsert_normalizations(conn, new_entries)

    if build_groups:
        selected_levels = tuple(levels) if levels is not None else ALL_MATCH_LEVELS
        groups = _build_groups(
            products,
            normalizations,
            min_confidence=cfg.matching_min_confidence,
            levels=selected_levels,
        )
        report.exact_groups = sum(1 for g in groups if g.match_level == "exact")
        report.same_brand_groups = sum(1 for g in groups if g.match_level == "same_brand")
        report.equivalent_groups = sum(1 for g in groups if g.match_level == "equivalent")
        report.previews = groups

        if not dry_run:
            _persist_groups(conn, groups)
            conn.commit()
    elif not dry_run:
        conn.commit()

    return report
