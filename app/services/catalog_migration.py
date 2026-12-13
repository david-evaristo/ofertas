"""Import external catalog metadata into `catalog_reference` and backfill products."""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from app.domain.exceptions import OffersError
from app.processing.catalog_enrichment import (
    build_catalog_index,
    load_online_catalog_metadata,
    resolve_catalog_match,
)
from app.processing.measures import extract_measure
from app.processing.normalizer import make_dedup_key, normalize_ean


@dataclass(frozen=True)
class ImportReport:
    """Summary of importing rows from a source SQLite database into `catalog_reference`."""

    source_rows_read: int
    reference_upserted: int
    skipped_without_metadata: int
    dry_run: bool = False


@dataclass(frozen=True)
class BackfillReport:
    """Summary of backfilling missing `ean` and `image_url` values in `products`."""

    products_checked: int
    eans_added: int
    images_added: int
    matched_exact_ean: int
    matched_strict_ean: int
    matched_representative_image: int
    dry_run: bool = False


def _clean_image_url(value: object) -> str | None:
    """Return a trimmed HTTP(S) image URL, or None when empty or invalid."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or not cleaned.startswith(("http://", "https://")):
        return None
    return cleaned


def _open_source_readonly(source_db_path: Path) -> sqlite3.Connection:
    """Open the source SQLite database in read-only mode."""
    resolved = source_db_path.expanduser().resolve()
    if not resolved.exists() or not resolved.is_file():
        raise OffersError(f"Source database not found: {source_db_path}")
    uri = f"file:{resolved.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def import_reference_catalog(
    dest_conn: sqlite3.Connection,
    source_db_path: Path,
    *,
    source_label: str = "site_extract",
    dry_run: bool = False,
) -> ImportReport:
    """Import EAN and image metadata from an external SQLite catalog into `catalog_reference`."""
    source_conn = _open_source_readonly(source_db_path)
    try:
        tables = {
            str(row["name"])
            for row in source_conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not {"products", "supermarkets"}.issubset(tables):
            raise OffersError(
                f"Source database {source_db_path} must contain "
                "'products' and 'supermarkets' tables"
            )

        rows = source_conn.execute(
            """
            SELECT
                s.slug AS supermarket_slug,
                p.external_id,
                p.ean,
                p.name,
                p.brand,
                p.unit,
                p.image_url,
                p.dedup_key
            FROM products p
            JOIN supermarkets s ON s.id = p.supermarket_id
            WHERE (p.ean IS NOT NULL AND TRIM(p.ean) != '')
               OR (p.image_url IS NOT NULL AND TRIM(p.image_url) != '')
            ORDER BY p.id ASC
            """
        ).fetchall()
    finally:
        source_conn.close()

    upserted = 0
    skipped = 0
    payloads: list[tuple[object, ...]] = []
    for row in rows:
        name = str(row["name"]).strip()
        if not name:
            skipped += 1
            continue
        raw_brand = row["brand"]
        brand = raw_brand.strip() if isinstance(raw_brand, str) and raw_brand.strip() else None
        unit = row["unit"].strip() if isinstance(row["unit"], str) and row["unit"].strip() else "un"
        ean = normalize_ean(str(row["ean"])) if row["ean"] is not None else None
        image_url = _clean_image_url(row["image_url"])
        if ean is None and image_url is None:
            skipped += 1
            continue

        measure = extract_measure(name, unit)
        base_unit = measure.base_unit if measure is not None else None
        base_quantity = float(measure.base_quantity) if measure is not None else None
        dedup_key = (
            str(row["dedup_key"]).strip()
            if row["dedup_key"]
            else make_dedup_key(name, brand, unit)
        )
        external_id = (
            str(row["external_id"]).strip()
            if row["external_id"] is not None and str(row["external_id"]).strip()
            else None
        )
        payloads.append(
            (
                str(row["supermarket_slug"]).strip(),
                external_id,
                ean,
                name,
                brand,
                unit,
                base_unit,
                base_quantity,
                image_url,
                dedup_key,
                source_label,
            )
        )
        upserted += 1

    if not dry_run and payloads:
        dest_conn.executemany(
            """
            INSERT INTO catalog_reference (
                supermarket_slug,
                external_id,
                ean,
                name,
                brand,
                unit,
                base_unit,
                base_quantity,
                image_url,
                dedup_key,
                source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(supermarket_slug, dedup_key) DO UPDATE SET
                external_id = COALESCE(excluded.external_id, catalog_reference.external_id),
                ean = COALESCE(excluded.ean, catalog_reference.ean),
                brand = COALESCE(excluded.brand, catalog_reference.brand),
                base_unit = COALESCE(excluded.base_unit, catalog_reference.base_unit),
                base_quantity = COALESCE(excluded.base_quantity, catalog_reference.base_quantity),
                image_url = COALESCE(excluded.image_url, catalog_reference.image_url),
                source = excluded.source,
                imported_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            """,
            payloads,
        )
        dest_conn.commit()

    return ImportReport(
        source_rows_read=len(rows),
        reference_upserted=upserted,
        skipped_without_metadata=skipped,
        dry_run=dry_run,
    )


def backfill_products_from_reference(
    dest_conn: sqlite3.Connection,
    *,
    supermarkets: Sequence[str] | None = None,
    allow_representative_image: bool = True,
    dry_run: bool = False,
) -> BackfillReport:
    """Backfill missing `ean` and `image_url` in `products` from `catalog_reference`."""
    clean_slugs = [slug.strip() for slug in (supermarkets or ()) if slug and slug.strip()]
    clauses = ["(p.ean IS NULL OR p.image_url IS NULL)"]
    params: list[object] = []
    if clean_slugs:
        placeholders = ", ".join("?" for _ in clean_slugs)
        clauses.append(f"s.slug IN ({placeholders})")
        params.extend(clean_slugs)

    target_rows = dest_conn.execute(
        f"""
        SELECT
            p.id,
            p.supermarket_id,
            s.slug AS supermarket_slug,
            p.name,
            p.brand,
            p.unit,
            p.base_unit,
            p.base_quantity,
            p.ean,
            p.image_url,
            p.enrichment_status
        FROM products p
        JOIN supermarkets s ON s.id = p.supermarket_id
        WHERE {' AND '.join(clauses)}
        ORDER BY p.id ASC
        """,
        params,
    ).fetchall()

    catalog = load_online_catalog_metadata(dest_conn, include_all_supermarkets=True)
    if not catalog or not target_rows:
        return BackfillReport(
            products_checked=len(target_rows),
            eans_added=0,
            images_added=0,
            matched_exact_ean=0,
            matched_strict_ean=0,
            matched_representative_image=0,
            dry_run=dry_run,
        )

    index = build_catalog_index(catalog)
    eans_added = 0
    images_added = 0
    matched_exact_ean = 0
    matched_strict_ean = 0
    matched_representative_image = 0

    for row in target_rows:
        existing_ean = row["ean"]
        existing_image = row["image_url"]
        result = resolve_catalog_match(
            name=str(row["name"]),
            brand=row["brand"],
            unit=str(row["unit"]),
            base_unit=row["base_unit"],
            base_quantity=(
                None if row["base_quantity"] is None else Decimal(str(row["base_quantity"]))
            ),
            existing_ean=existing_ean,
            supermarket_id=int(row["supermarket_id"]),
            supermarket_slug=str(row["supermarket_slug"]),
            index=index,
            allow_representative_image=allow_representative_image,
        )
        if result is None:
            continue

        new_ean = existing_ean or result.ean
        new_image = existing_image or result.image_url
        if new_ean == existing_ean and new_image == existing_image:
            continue

        if existing_ean is None and new_ean is not None:
            eans_added += 1
        if existing_image is None and new_image is not None:
            images_added += 1

        if result.match_type == "exact_ean":
            matched_exact_ean += 1
        elif result.match_type == "strict_ean":
            matched_strict_ean += 1
        else:
            matched_representative_image += 1

        if not dry_run:
            new_status = "matched" if new_ean is not None else str(row["enrichment_status"])
            dest_conn.execute(
                """
                UPDATE products
                SET ean = ?,
                    image_url = ?,
                    enrichment_status = ?,
                    enriched_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                WHERE id = ?
                """,
                (new_ean, new_image, new_status, row["id"]),
            )

    if not dry_run:
        dest_conn.commit()

    return BackfillReport(
        products_checked=len(target_rows),
        eans_added=eans_added,
        images_added=images_added,
        matched_exact_ean=matched_exact_ean,
        matched_strict_ean=matched_strict_ean,
        matched_representative_image=matched_representative_image,
        dry_run=dry_run,
    )
