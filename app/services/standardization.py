"""Standardize active products into canonical names, brands, categories, and measures."""

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from time import monotonic

from app.config import Settings, get_settings
from app.processing.product_normalizer import (
    GeminiProductNormalizer,
    NormalizedProductItem,
    ProductNormalizerProtocol,
    ProductToNormalize,
    compute_source_hash,
    normalize_product_deterministic,
)

logger = logging.getLogger(__name__)


@dataclass
class StandardizationReport:
    """Operational summary returned by `standardize_active_products`."""

    products_total: int = 0
    cache_hits: int = 0
    llm_normalized: int = 0
    deterministic_normalized: int = 0
    dry_run: bool = False


def _load_active_products(
    conn: sqlite3.Connection,
    *,
    supermarket_slugs: Sequence[str] | None = None,
) -> list[ProductToNormalize]:
    """Load distinct active products eligible for semantic standardization."""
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
        ProductToNormalize(
            product_id=int(row["product_id"]),
            name=str(row["name"]),
            brand=row["brand"],
            unit=str(row["unit"]),
            category_name=row["category_name"],
        )
        for row in rows
    ]


def _load_cached_hashes(
    conn: sqlite3.Connection,
    prompt_version: str,
) -> dict[int, str]:
    """Load cached `source_hash` values keyed by `product_id`."""
    rows = conn.execute(
        """
        SELECT product_id, source_hash
        FROM product_normalizations
        WHERE prompt_version = ?
        """,
        (prompt_version,),
    ).fetchall()
    return {int(row["product_id"]): str(row["source_hash"]) for row in rows}


def _upsert_normalizations(
    conn: sqlite3.Connection,
    entries: Sequence[tuple[str, NormalizedProductItem, str | None, str]],
) -> None:
    """Persist standardized product records and mirror base measures onto `products`."""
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
    conn.executemany(
        """
        UPDATE products
        SET base_unit = COALESCE(base_unit, ?),
            base_quantity = COALESCE(base_quantity, ?)
        WHERE id = ?
        """,
        [
            (item.base_unit, item.base_quantity, item.product_id)
            for _, item, _, _ in entries
            if item.base_unit is not None and item.base_quantity is not None
        ],
    )


def _emit_progress(
    message: str,
    on_progress: Callable[[str], None] | None,
) -> None:
    """Log an info message and forward it to the optional progress callback."""
    logger.info("%s", message)
    if on_progress is not None:
        on_progress(message)


def standardize_active_products(
    conn: sqlite3.Connection,
    settings: Settings | None = None,
    *,
    supermarkets: Sequence[str] | None = None,
    use_llm: bool = True,
    dry_run: bool = False,
    normalizer: ProductNormalizerProtocol | None = None,
    on_progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> StandardizationReport:
    """Standardize active products in batches, caching results in `product_normalizations`."""
    cfg = settings or get_settings()
    report = StandardizationReport(dry_run=dry_run)
    started = monotonic()
    scope = ",".join(supermarkets) if supermarkets else "all"

    products = _load_active_products(conn, supermarket_slugs=supermarkets)
    report.products_total = len(products)
    _emit_progress(
        f"Standardization started (scope={scope}, active={len(products)}, use_llm={use_llm})",
        on_progress,
    )
    if not products:
        return report

    prompt_version = (
        normalizer.prompt_version if normalizer is not None else cfg.matching_prompt_version
    )
    cached_hashes = _load_cached_hashes(conn, prompt_version)

    pending: list[tuple[str, ProductToNormalize]] = []
    for prod in products:
        source_hash = compute_source_hash(prod)
        if cached_hashes.get(prod.product_id) == source_hash:
            report.cache_hits += 1
        else:
            pending.append((source_hash, prod))

    if not pending:
        _emit_progress(
            f"Standardization cache: HIT ({report.cache_hits}/{report.products_total} cached, "
            f"0 LLM calls)",
            on_progress,
        )
        return report

    _emit_progress(
        f"Standardization cache: {report.cache_hits}/{report.products_total} cached, "
        f"{len(pending)} pending",
        on_progress,
    )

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

    total_pending = len(pending)
    if active_normalizer is not None and use_llm:
        batch_size = max(1, cfg.matching_batch_size)
        total_batches = (total_pending + batch_size - 1) // batch_size
        processed = 0
        for batch_index, idx in enumerate(range(0, total_pending, batch_size), start=1):
            if should_stop is not None and should_stop():
                _emit_progress(
                    f"Standardization cancelled before batch {batch_index}/{total_batches} "
                    f"({processed}/{total_pending} saved)",
                    on_progress,
                )
                break
            chunk = pending[idx : idx + batch_size]
            batch_started = monotonic()
            _emit_progress(
                f"Standardizing batch {batch_index}/{total_batches} "
                f"({len(chunk)} products) via {active_normalizer.model_name}",
                on_progress,
            )
            items = asyncio.run(active_normalizer.normalize_batch([p for _, p in chunk]))
            by_id = {item.product_id: item for item in items}
            batch_entries: list[tuple[str, NormalizedProductItem, str | None, str]] = []
            for source_hash, prod_input in chunk:
                norm_item = by_id.get(prod_input.product_id) or normalize_product_deterministic(
                    prod_input
                )
                batch_entries.append(
                    (
                        source_hash,
                        norm_item,
                        active_normalizer.model_name,
                        active_normalizer.prompt_version,
                    )
                )
                report.llm_normalized += 1
            if not dry_run and batch_entries:
                _upsert_normalizations(conn, batch_entries)
                conn.commit()
            processed += len(chunk)
            _emit_progress(
                f"Standardized batch {batch_index}/{total_batches} saved "
                f"({processed}/{total_pending} products) in {monotonic() - batch_started:.2f}s",
                on_progress,
            )
    else:
        progress_step = max(1, min(50, total_pending))
        batch_entries = []
        for index, (source_hash, prod_input) in enumerate(pending, start=1):
            if should_stop is not None and should_stop():
                break
            norm_item = normalize_product_deterministic(prod_input)
            batch_entries.append((source_hash, norm_item, "deterministic", prompt_version))
            report.deterministic_normalized += 1
            if index % progress_step == 0 or index == total_pending:
                if not dry_run and batch_entries:
                    _upsert_normalizations(conn, batch_entries)
                    conn.commit()
                    batch_entries = []
                _emit_progress(
                    f"Standardized {index}/{total_pending} products (deterministic)",
                    on_progress,
                )
        if not dry_run and batch_entries:
            _upsert_normalizations(conn, batch_entries)
            conn.commit()

    _emit_progress(
        f"Standardization finished in {monotonic() - started:.2f}s: "
        f"total={report.products_total}, cache_hits={report.cache_hits}, "
        f"llm={report.llm_normalized}, deterministic={report.deterministic_normalized}",
        on_progress,
    )
    return report
