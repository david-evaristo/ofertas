"""Enrich active products missing EAN or image_url via local DB and Open Food Facts."""

import asyncio
import logging
import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from time import monotonic
from typing import Literal, Protocol

import httpx

from app.config import Settings, get_settings
from app.processing.catalog_enrichment import (
    _VARIANT_GUARD_TOKENS,
    CatalogMetadata,
    _clean_match_tokens,
    _extract_measure,
    _significant_tokens,
    build_catalog_index,
    is_multi_variant_offer,
    load_online_catalog_metadata,
    resolve_catalog_match,
)
from app.processing.measures import BaseUnit, extract_measure, normalize_measure_pair
from app.processing.normalizer import _normalize_key_part, normalize_ean
from app.processing.savegnago_sitemap import PdpMetadata, validate_pdp_against_product
from app.services.pdf_image_backfill import backfill_pdf_images
from app.services.savegnago_catalog_sync import sync_savegnago_catalog

logger = logging.getLogger(__name__)

LookupStatus = Literal["matched", "not_found", "ambiguous", "error"]
OPEN_FOOD_FACTS_SEARCH_URL = "https://search.openfoodfacts.org/search"
_QUERY_NOISE_RE = re.compile(
    r"\b(?:pacote|pct|pote|lata|latinha|vidro|pet|sache|sachê|caixa|cartucho|"
    r"bandeja|peca|peça|cry|ln|vp|tp|garrafa|frasco)\b",
    re.IGNORECASE,
)
_LANG_TAG_RE = re.compile(r"^[a-z]{2}:", re.IGNORECASE)


@dataclass(frozen=True)
class LookupMatch:
    """Result of querying a remote product catalog for one active product."""

    status: LookupStatus
    ean: str | None = None
    image_url: str | None = None


@dataclass(frozen=True)
class ActiveProductToEnrich:
    """Minimal active product row eligible for EAN/image enrichment."""

    product_id: int
    supermarket_id: int
    supermarket_slug: str
    name: str
    brand: str | None
    unit: str
    base_unit: BaseUnit | None
    base_quantity: Decimal | None
    ean: str | None
    image_url: str | None


@dataclass
class EnrichmentReport:
    """Operational summary returned by `enrich_active_products`."""

    active_products_checked: int = 0
    eans_added_local: int = 0
    eans_added_remote: int = 0
    images_added: int = 0
    not_found: int = 0
    ambiguous: int = 0
    skipped_no_brand: int = 0
    dry_run: bool = False


@dataclass(frozen=True)
class RevalidationFinding:
    """One active matched product flagged for enrichment cleanup."""

    product_id: int
    supermarket_slug: str
    product_name: str
    reference_name: str | None
    ean: str
    reason: str
    clear_image: bool


@dataclass
class RevalidationReport:
    """Operational summary returned by `revalidate_enriched_products`."""

    products_checked: int = 0
    products_rejected: int = 0
    images_cleared: int = 0
    findings: list[RevalidationFinding] = field(default_factory=list)
    dry_run: bool = False


class RemoteCatalogLookup(Protocol):
    """Protocol for remote EAN/image lookup providers (e.g. Open Food Facts)."""

    async def lookup_many(
        self,
        products: Sequence[ActiveProductToEnrich],
        *,
        on_progress: Callable[[str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        offset: int = 0,
        total_overall: int | None = None,
    ) -> dict[int, LookupMatch]:
        """Look up EAN and image metadata for a batch of active products."""


def _measures_close(
    target_unit: BaseUnit | None,
    target_qty: Decimal | None,
    cand_unit: BaseUnit | None,
    cand_qty: Decimal | None,
) -> bool:
    """Return True when two normalized measures match within 2% tolerance."""
    if target_unit is None or target_qty is None:
        return True
    if cand_unit != target_unit or cand_qty is None or cand_qty <= 0:
        return False
    diff = abs(target_qty - cand_qty)
    return diff <= (target_qty * Decimal("0.02"))


def _extract_candidate_brands(raw_brands: object) -> set[str]:
    """Extract normalized brand tokens from a string or Search-a-licious tag list."""
    if isinstance(raw_brands, list):
        parts = [_LANG_TAG_RE.sub("", str(item)) for item in raw_brands]
        return _significant_tokens(" ".join(parts))
    return _significant_tokens(str(raw_brands or ""))


def _build_search_query(product: ActiveProductToEnrich) -> str:
    """Build a clean search query without packaging noise or duplicated brand."""
    cleaned_name = _QUERY_NOISE_RE.sub(" ", product.name)
    cleaned_name = re.sub(r"[/\-]+", " ", cleaned_name)
    cleaned_name = re.sub(r"\s+", " ", cleaned_name).strip()
    brand = (product.brand or "").strip()
    if brand and _normalize_key_part(brand) not in _normalize_key_part(cleaned_name):
        return f"{brand} {cleaned_name}".strip()
    return cleaned_name or product.name


def _build_short_query(product: ActiveProductToEnrich) -> str | None:
    """Build a shorter fallback query (`<primary word> <brand> <measure>`) for zero-hit items."""
    brand = (product.brand or "").strip()
    if not brand:
        return None
    brand_tokens = _significant_tokens(brand)
    measure = _extract_measure(f"{product.name} {product.unit}")
    measure_slug = _normalize_key_part(measure) if measure else ""

    cleaned = _QUERY_NOISE_RE.sub(" ", product.name)
    cleaned = re.sub(r"[/\-]+", " ", cleaned)
    primary_word: str | None = None
    for raw_word in cleaned.split():
        slug = _normalize_key_part(raw_word)
        if not slug or len(slug) < 3:
            continue
        if slug in brand_tokens or slug == measure_slug:
            continue
        if slug in {"com", "sem", "para", "tipo", "tradicional", "extra", "sabor", "sabores"}:
            continue
        primary_word = raw_word
        break

    parts = [p for p in (primary_word, brand, measure) if p]
    if len(parts) < 2:
        return None
    return " ".join(parts)


def match_openfoodfacts_candidates(
    product: ActiveProductToEnrich,
    candidates: Sequence[dict[str, object]],
) -> LookupMatch:
    """Conservatively pick a single matching EAN/image from Open Food Facts results."""
    if is_multi_variant_offer(product.name, product.unit, product.brand):
        return LookupMatch(status="not_found")

    brand_tokens = _significant_tokens(product.brand or "")
    if not brand_tokens:
        return LookupMatch(status="not_found")

    product_tokens = _clean_match_tokens(product.name, product.brand)
    target_guards = product_tokens & _VARIANT_GUARD_TOKENS
    target_fps = {t for t in product_tokens if t.startswith("fps") and len(t) > 3}
    target_measure = normalize_measure_pair(product.base_unit, product.base_quantity)
    if target_measure is None:
        target_measure = extract_measure(product.name, product.unit)

    scored_by_ean: dict[str, tuple[float, str | None]] = {}
    for cand in candidates:
        raw_code = str(cand.get("code") or "")
        ean = normalize_ean(raw_code)
        if ean is None:
            continue

        cand_brands = _extract_candidate_brands(cand.get("brands"))
        cand_name = str(cand.get("product_name") or "")
        cand_tokens = _clean_match_tokens(cand_name) | cand_brands
        if not (brand_tokens & cand_brands) and not (brand_tokens & cand_tokens):
            continue

        cand_guards = cand_tokens & _VARIANT_GUARD_TOKENS
        if target_guards != cand_guards:
            continue
        cand_fps = {t for t in cand_tokens if t.startswith("fps") and len(t) > 3}
        if target_fps and cand_fps and target_fps != cand_fps:
            continue

        cand_qty = str(cand.get("quantity") or "")
        cand_measure = extract_measure(cand_name, cand_qty)
        if target_measure is not None and not _measures_close(
            target_measure.base_unit,
            target_measure.base_quantity,
            cand_measure.base_unit if cand_measure else None,
            cand_measure.base_quantity if cand_measure else None,
        ):
            continue

        non_brand_prod = product_tokens - brand_tokens
        overlap = len(non_brand_prod & cand_tokens)
        if overlap < 1 and len(non_brand_prod) >= 1:
            continue

        union = len(product_tokens | cand_tokens)
        score = (len(product_tokens & cand_tokens) / union) if union else 0.0
        if score < 0.45:
            continue

        raw_img = cand.get("image_front_url") or cand.get("image_url")
        image_url = str(raw_img).strip() if isinstance(raw_img, str) and raw_img.strip() else None
        prev = scored_by_ean.get(ean)
        if prev is None or score > prev[0]:
            scored_by_ean[ean] = (score, image_url)

    if len(scored_by_ean) == 1:
        ean, (_, image_url) = next(iter(scored_by_ean.items()))
        return LookupMatch(status="matched", ean=ean, image_url=image_url)
    if len(scored_by_ean) > 1:
        ranked = sorted(scored_by_ean.items(), key=lambda item: item[1][0], reverse=True)
        best_ean, (best_score, best_img) = ranked[0]
        second_score = ranked[1][1][0]
        if best_score >= 0.50 and (best_score - second_score) >= 0.10:
            return LookupMatch(status="matched", ean=best_ean, image_url=best_img)
        return LookupMatch(status="ambiguous")
    return LookupMatch(status="not_found")


class OpenFoodFactsLookup:
    """Lightweight HTTP client querying Open Food Facts Search-a-licious API."""

    def __init__(
        self,
        *,
        user_agent: str,
        timeout_seconds: float = 10.0,
        delay_seconds: float = 0.15,
        max_concurrency: int = 4,
    ) -> None:
        """Configure HTTP headers, timeout, concurrency, and polite pacing."""
        self._user_agent = user_agent
        self._timeout_seconds = timeout_seconds
        self._delay_seconds = max(0.0, delay_seconds)
        self._max_concurrency = max(1, max_concurrency)

    async def _search_hits(
        self,
        client: httpx.AsyncClient,
        query: str,
    ) -> list[dict[str, object]]:
        """Execute one Search-a-licious query and return the raw hit list."""
        response = await client.get(
            OPEN_FOOD_FACTS_SEARCH_URL,
            params={
                "q": query,
                "langs": "pt",
                "page_size": 10,
            },
        )
        response.raise_for_status()
        payload = response.json()
        raw_products = payload.get("hits") if isinstance(payload, dict) else []
        return raw_products if isinstance(raw_products, list) else []

    async def lookup_many(
        self,
        products: Sequence[ActiveProductToEnrich],
        *,
        on_progress: Callable[[str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        offset: int = 0,
        total_overall: int | None = None,
    ) -> dict[int, LookupMatch]:
        """Query Open Food Facts concurrently (bounded by semaphore) for a batch."""
        results: dict[int, LookupMatch] = {}
        if not products:
            return results

        total_display = total_overall if total_overall is not None else len(products)
        semaphore = asyncio.Semaphore(self._max_concurrency)
        completed = 0
        headers = {"User-Agent": self._user_agent}

        async with httpx.AsyncClient(timeout=self._timeout_seconds, headers=headers) as client:

            async def _lookup_one(prod: ActiveProductToEnrich) -> None:
                nonlocal completed
                if should_stop is not None and should_stop():
                    return
                async with semaphore:
                    if should_stop is not None and should_stop():
                        return
                    if self._delay_seconds > 0:
                        await asyncio.sleep(self._delay_seconds)
                    item_started = monotonic()
                    primary_query = _build_search_query(prod)
                    try:
                        candidates = await self._search_hits(client, primary_query)
                        if not candidates:
                            short_query = _build_short_query(prod)
                            if short_query and short_query.lower() != primary_query.lower():
                                candidates = await self._search_hits(client, short_query)
                        match = match_openfoodfacts_candidates(prod, candidates)
                    except (httpx.HTTPError, ValueError) as exc:
                        logger.warning(
                            "Open Food Facts [%s] failed for %r: %s",
                            prod.supermarket_slug,
                            prod.name,
                            exc,
                        )
                        match = LookupMatch(status="error")

                    results[prod.product_id] = match
                    completed += 1
                    elapsed = monotonic() - item_started
                    detail = f"ean={match.ean}" if match.ean else match.status
                    msg = (
                        f"Open Food Facts {offset + completed}/{total_display} "
                        f"[{prod.supermarket_slug}] {prod.name}: {detail} ({elapsed:.2f}s)"
                    )
                    logger.info("%s", msg)
                    if on_progress is not None:
                        on_progress(msg)

            await asyncio.gather(*(_lookup_one(prod) for prod in products))
        return results


def _load_active_products_to_enrich(
    conn: sqlite3.Connection,
    *,
    supermarket_slugs: Sequence[str] | None = None,
    retry_not_found: bool = False,
) -> list[ActiveProductToEnrich]:
    """Load active products missing `ean` or `image_url` eligible for enrichment."""
    clean_slugs = [slug.strip() for slug in (supermarket_slugs or ()) if slug and slug.strip()]
    clauses = [
        "EXISTS (SELECT 1 FROM offers o WHERE o.product_id = p.id AND o.is_active = 1)",
        "(p.ean IS NULL OR p.image_url IS NULL)",
    ]
    params: list[object] = []
    if not retry_not_found:
        clauses.append("p.enrichment_status = 'pending'")
    if clean_slugs:
        placeholders = ", ".join("?" for _ in clean_slugs)
        clauses.append(f"s.slug IN ({placeholders})")
        params.extend(clean_slugs)

    rows = conn.execute(
        f"""
        SELECT
            p.id AS product_id,
            p.supermarket_id,
            s.slug AS supermarket_slug,
            p.name,
            p.brand,
            p.unit,
            p.base_unit,
            p.base_quantity,
            p.ean,
            p.image_url
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE {' AND '.join(clauses)}
        ORDER BY p.id ASC
        """,
        params,
    ).fetchall()
    return [
        ActiveProductToEnrich(
            product_id=int(row["product_id"]),
            supermarket_id=int(row["supermarket_id"]),
            supermarket_slug=str(row["supermarket_slug"]),
            name=str(row["name"]),
            brand=row["brand"],
            unit=str(row["unit"]),
            base_unit=row["base_unit"],
            base_quantity=(
                None if row["base_quantity"] is None else Decimal(str(row["base_quantity"]))
            ),
            ean=row["ean"],
            image_url=row["image_url"],
        )
        for row in rows
    ]


def _load_known_catalog(conn: sqlite3.Connection) -> list[CatalogMetadata]:
    """Load all products and reference catalog entries carrying an EAN or image URL."""
    catalog = load_online_catalog_metadata(conn, include_all_supermarkets=True)
    seen_keys = {(item.supermarket_slug, item.dedup_key) for item in catalog}
    rows = conn.execute(
        """
        SELECT DISTINCT p.supermarket_id, s.slug AS supermarket_slug, p.name, p.brand,
               p.dedup_key, p.ean, p.image_url, p.base_unit, p.base_quantity
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE p.ean IS NOT NULL OR p.image_url IS NOT NULL
        ORDER BY p.id ASC
        """
    ).fetchall()
    for row in rows:
        key = (str(row["supermarket_slug"]), str(row["dedup_key"]))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        catalog.append(
            CatalogMetadata(
                name=str(row["name"]),
                brand=row["brand"],
                dedup_key=str(row["dedup_key"]),
                ean=row["ean"],
                image_url=row["image_url"],
                supermarket_id=int(row["supermarket_id"]),
                supermarket_slug=str(row["supermarket_slug"]),
                base_unit=row["base_unit"],
                base_quantity=(
                    None if row["base_quantity"] is None else Decimal(str(row["base_quantity"]))
                ),
            )
        )
    return catalog


def _emit_progress(
    message: str,
    on_progress: Callable[[str], None] | None,
) -> None:
    """Log an info message and forward it to the optional progress callback."""
    logger.info("%s", message)
    if on_progress is not None:
        on_progress(message)


def enrich_active_products(
    conn: sqlite3.Connection,
    settings: Settings | None = None,
    *,
    supermarkets: Sequence[str] | None = None,
    use_openfoodfacts: bool = True,
    use_sitemap: bool = False,
    retry_not_found: bool = False,
    dry_run: bool = False,
    batch_size: int = 10,
    max_concurrency: int = 4,
    lookup: RemoteCatalogLookup | None = None,
    on_progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> EnrichmentReport:
    """Enrich active products missing EAN/image via local catalog then Open Food Facts."""
    cfg = settings or get_settings()
    report = EnrichmentReport(dry_run=dry_run)
    started = monotonic()
    scope = ",".join(supermarkets) if supermarkets else "all"

    if use_sitemap and (supermarkets is None or "savegnago" in supermarkets):
        sync_report = asyncio.run(
            sync_savegnago_catalog(
                conn,
                cfg,
                dry_run=dry_run,
                should_stop=should_stop,
            )
        )
        _emit_progress(
            "Savegnago sitemap sync: "
            f"matched={sync_report.sitemap_matched}, "
            f"fetched={sync_report.pdp_fetched}, "
            f"updated={sync_report.products_updated}",
            on_progress,
        )

    targets = _load_active_products_to_enrich(
        conn,
        supermarket_slugs=supermarkets,
        retry_not_found=retry_not_found,
    )
    report.active_products_checked = len(targets)
    _emit_progress(
        f"Enrichment started (scope={scope}, pending={len(targets)}, "
        f"openfoodfacts={use_openfoodfacts})",
        on_progress,
    )
    if not targets:
        pdf_report = backfill_pdf_images(
            conn,
            cfg,
            supermarkets=supermarkets,
            dry_run=dry_run,
            on_progress=on_progress,
            should_stop=should_stop,
        )
        report.images_added += pdf_report.products_updated
        return report

    # Stage 1: local catalog + catalog_reference cross-supermarket lookup
    catalog = _load_known_catalog(conn)
    catalog_index = build_catalog_index(catalog) if catalog else None

    total_targets = len(targets)
    progress_step = max(1, min(25, total_targets))
    remote_candidates: list[ActiveProductToEnrich] = []
    for index, prod in enumerate(targets, start=1):
        new_ean = prod.ean
        new_image = prod.image_url

        if catalog_index is not None:
            match = resolve_catalog_match(
                name=prod.name,
                brand=prod.brand,
                unit=prod.unit,
                base_unit=prod.base_unit,
                base_quantity=prod.base_quantity,
                existing_ean=prod.ean,
                supermarket_id=prod.supermarket_id,
                supermarket_slug=prod.supermarket_slug,
                index=catalog_index,
                allow_representative_image=False,
            )
            if match is not None:
                if new_ean is None and match.ean:
                    new_ean = match.ean
                    report.eans_added_local += 1
                if new_image is None and match.image_url:
                    new_image = match.image_url
                    report.images_added += 1

        if new_ean != prod.ean or new_image != prod.image_url:
            if not dry_run:
                status = "matched" if new_ean is not None else "pending"
                conn.execute(
                    """
                    UPDATE products
                    SET ean = ?,
                        image_url = ?,
                        enrichment_status = ?,
                        enriched_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                        updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    WHERE id = ?
                    """,
                    (new_ean, new_image, status, prod.product_id),
                )

        if new_ean is None:
            if not (prod.brand and prod.brand.strip()):
                report.skipped_no_brand += 1
                if not dry_run:
                    conn.execute(
                        """
                        UPDATE products
                        SET enrichment_status = 'skipped',
                            enriched_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                        WHERE id = ?
                        """,
                        (prod.product_id,),
                    )
            elif use_openfoodfacts:
                remote_candidates.append(
                    ActiveProductToEnrich(
                        product_id=prod.product_id,
                        supermarket_id=prod.supermarket_id,
                        supermarket_slug=prod.supermarket_slug,
                        name=prod.name,
                        brand=prod.brand,
                        unit=prod.unit,
                        base_unit=prod.base_unit,
                        base_quantity=prod.base_quantity,
                        ean=new_ean,
                        image_url=new_image,
                    )
                )

        if index % progress_step == 0 or index == total_targets:
            _emit_progress(
                f"Local catalog checked {index}/{total_targets} "
                f"(eans={report.eans_added_local}, images={report.images_added}, "
                f"skipped_no_brand={report.skipped_no_brand}, "
                f"queued_remote={len(remote_candidates)})",
                on_progress,
            )

    if not dry_run:
        conn.commit()

    # Stage 2: Open Food Facts lookup in batches, committing each batch to SQLite
    if use_openfoodfacts and remote_candidates and not (should_stop and should_stop()):
        chunk_size = max(1, batch_size)
        total_remote = len(remote_candidates)
        total_batches = (total_remote + chunk_size - 1) // chunk_size
        _emit_progress(
            f"Querying Open Food Facts for {total_remote} branded product(s) "
            f"in {total_batches} batch(es) of {chunk_size} (concurrency={max_concurrency})",
            on_progress,
        )
        provider = lookup or OpenFoodFactsLookup(
            user_agent=cfg.scraper_user_agent,
            max_concurrency=max_concurrency,
        )
        processed_remote = 0
        for batch_index, start in enumerate(range(0, total_remote, chunk_size), start=1):
            if should_stop is not None and should_stop():
                _emit_progress(
                    f"Enrichment cancelled before batch {batch_index}/{total_batches} "
                    f"({processed_remote}/{total_remote} saved)",
                    on_progress,
                )
                break

            chunk = remote_candidates[start : start + chunk_size]
            remote_results = asyncio.run(
                provider.lookup_many(
                    chunk,
                    on_progress=on_progress,
                    should_stop=should_stop,
                    offset=start,
                    total_overall=total_remote,
                )
            )
            batch_matched = 0
            for prod in chunk:
                res = remote_results.get(prod.product_id)
                if res is None:
                    continue
                processed_remote += 1
                if res.status == "matched" and res.ean:
                    report.eans_added_remote += 1
                    batch_matched += 1
                    final_image = prod.image_url or res.image_url
                    if prod.image_url is None and res.image_url:
                        report.images_added += 1
                    if not dry_run:
                        conn.execute(
                            """
                            UPDATE products
                            SET ean = ?,
                                image_url = ?,
                                enrichment_status = 'matched',
                                enriched_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                            WHERE id = ?
                            """,
                            (res.ean, final_image, prod.product_id),
                        )
                elif res.status == "ambiguous":
                    report.ambiguous += 1
                    if not dry_run:
                        conn.execute(
                            """
                            UPDATE products
                            SET enrichment_status = 'ambiguous',
                                enriched_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                            WHERE id = ?
                            """,
                            (prod.product_id,),
                        )
                elif res.status == "error":
                    # Keep `pending` so transient network/API errors can be retried later.
                    continue
                else:
                    report.not_found += 1
                    if not dry_run:
                        conn.execute(
                            """
                            UPDATE products
                            SET enrichment_status = 'not_found',
                                enriched_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                            WHERE id = ?
                            """,
                            (prod.product_id,),
                        )

            if not dry_run:
                conn.commit()
            _emit_progress(
                f"Batch {batch_index}/{total_batches} saved "
                f"({processed_remote}/{total_remote}, batch_eans={batch_matched}, "
                f"total_eans_off={report.eans_added_remote})",
                on_progress,
            )

    if should_stop is None or not should_stop():
        pdf_report = backfill_pdf_images(
            conn,
            cfg,
            supermarkets=supermarkets,
            dry_run=dry_run,
            on_progress=on_progress,
            should_stop=should_stop,
        )
        report.images_added += pdf_report.products_updated

    _emit_progress(
        f"Enrichment finished in {monotonic() - started:.2f}s: "
        f"checked={report.active_products_checked}, eans_local={report.eans_added_local}, "
        f"eans_off={report.eans_added_remote}, images={report.images_added}, "
        f"not_found={report.not_found}, ambiguous={report.ambiguous}, "
        f"skipped_no_brand={report.skipped_no_brand}",
        on_progress,
    )
    return report


def revalidate_enriched_products(
    conn: sqlite3.Connection,
    *,
    supermarkets: Sequence[str] | None = None,
    dry_run: bool = False,
) -> RevalidationReport:
    """Audit active `matched` products and reset invalid EAN assignments."""
    clean_slugs = [slug.strip() for slug in (supermarkets or ()) if slug and slug.strip()]
    slug_filter = ""
    params: list[object] = []
    if clean_slugs:
        placeholders = ", ".join("?" for _ in clean_slugs)
        slug_filter = f"AND s.slug IN ({placeholders})"
        params.extend(clean_slugs)

    rows = conn.execute(
        f"""
        SELECT
            p.id,
            s.slug AS supermarket_slug,
            p.name,
            p.brand,
            p.unit,
            p.base_unit,
            p.base_quantity,
            p.ean,
            p.image_url
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE p.enrichment_status = 'matched'
          AND p.ean IS NOT NULL
          {slug_filter}
          AND EXISTS (
              SELECT 1 FROM offers o WHERE o.product_id = p.id AND o.is_active = 1
          )
        ORDER BY p.id ASC
        """,
        params,
    ).fetchall()

    report = RevalidationReport(products_checked=len(rows), dry_run=dry_run)
    for row in rows:
        product_id = int(row["id"])
        supermarket_slug = str(row["supermarket_slug"])
        product_name = str(row["name"])
        product_brand = row["brand"]
        product_unit = str(row["unit"])
        product_base_unit = row["base_unit"]
        product_base_qty = (
            None if row["base_quantity"] is None else Decimal(str(row["base_quantity"]))
        )
        ean = str(row["ean"])
        image_url: str | None = row["image_url"]

        ref_rows = conn.execute(
            """
            SELECT external_id, ean, name, brand, unit, image_url, product_url, category_path
            FROM catalog_reference
            WHERE supermarket_slug = ? AND ean = ?
            ORDER BY id ASC
            """,
            (supermarket_slug, ean),
        ).fetchall()

        rejection_reason: str | None = None
        rejected_ref_name: str | None = None
        rejected_ref_images: set[str] = set()

        if is_multi_variant_offer(product_name, product_unit, product_brand):
            rejection_reason = "multi_variant_offer"
            if ref_rows:
                rejected_ref_name = str(ref_rows[0]["name"])
                rejected_ref_images = {
                    str(r["image_url"]) for r in ref_rows if r["image_url"]
                }
        elif normalize_ean(ean) is None:
            rejection_reason = "invalid_ean"
            if ref_rows:
                rejected_ref_name = str(ref_rows[0]["name"])
                rejected_ref_images = {
                    str(r["image_url"]) for r in ref_rows if r["image_url"]
                }
        elif ref_rows:
            validations = [
                (
                    r,
                    validate_pdp_against_product(
                        product_name=product_name,
                        product_brand=product_brand,
                        product_unit=product_unit,
                        product_base_unit=product_base_unit,
                        product_base_quantity=product_base_qty,
                        pdp=PdpMetadata(
                            product_url=str(r["product_url"] or ""),
                            external_id=r["external_id"],
                            sku_id=None,
                            ean=r["ean"],
                            name=str(r["name"]),
                            brand=r["brand"],
                            unit=str(r["unit"] or "un"),
                            image_url=r["image_url"],
                            category_path=r["category_path"],
                        ),
                    ),
                )
                for r in ref_rows
            ]
            if not any(res.is_valid for _, res in validations):
                first_ref, first_res = validations[0]
                rejection_reason = first_res.reason or "pdp_validation_failed"
                rejected_ref_name = str(first_ref["name"])
                rejected_ref_images = {
                    str(r["image_url"]) for r in ref_rows if r["image_url"]
                }

        if rejection_reason is None:
            continue

        clear_image = bool(
            image_url
            and not image_url.startswith("/api/media/")
            and image_url in rejected_ref_images
        )
        finding = RevalidationFinding(
            product_id=product_id,
            supermarket_slug=supermarket_slug,
            product_name=product_name,
            reference_name=rejected_ref_name,
            ean=ean,
            reason=rejection_reason,
            clear_image=clear_image,
        )
        report.findings.append(finding)
        report.products_rejected += 1
        if clear_image:
            report.images_cleared += 1

        if not dry_run:
            if clear_image:
                conn.execute(
                    """
                    UPDATE products
                    SET ean = NULL,
                        external_id = NULL,
                        sku_id = NULL,
                        image_url = NULL,
                        enrichment_status = 'pending',
                        enriched_at = NULL,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    WHERE id = ?
                    """,
                    (product_id,),
                )
            else:
                conn.execute(
                    """
                    UPDATE products
                    SET ean = NULL,
                        external_id = NULL,
                        sku_id = NULL,
                        enrichment_status = 'pending',
                        enriched_at = NULL,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    WHERE id = ?
                    """,
                    (product_id,),
                )

    if not dry_run:
        conn.commit()
    return report
