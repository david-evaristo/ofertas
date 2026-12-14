"""Shared persistence helpers for PDP metadata in `catalog_reference` and `products`."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from app.processing.measures import extract_measure
from app.processing.normalizer import make_dedup_key
from app.processing.savegnago_sitemap import PdpMetadata


@dataclass(frozen=True)
class PdpApplication:
    """Metadata fields actually written to a `products` row from a PDP."""

    updated: bool
    ean_added: bool
    image_added: bool
    brand_added: bool
    category_added: bool


def upsert_reference_entry(
    conn: sqlite3.Connection,
    meta: PdpMetadata,
    *,
    supermarket_slug: str,
    source: str,
) -> None:
    """Insert or update one `catalog_reference` row from PDP metadata."""
    dedup_key = make_dedup_key(meta.name, meta.brand, meta.unit)
    measure = extract_measure(meta.name, meta.unit)
    base_unit = measure.base_unit if measure is not None else None
    base_quantity = float(measure.base_quantity) if measure is not None else None

    conn.execute(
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
            product_url,
            category_path,
            dedup_key,
            source,
            updated_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
            strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        )
        ON CONFLICT(supermarket_slug, dedup_key) DO UPDATE SET
            external_id = COALESCE(excluded.external_id, catalog_reference.external_id),
            ean = COALESCE(excluded.ean, catalog_reference.ean),
            brand = COALESCE(excluded.brand, catalog_reference.brand),
            base_unit = COALESCE(excluded.base_unit, catalog_reference.base_unit),
            base_quantity = COALESCE(excluded.base_quantity, catalog_reference.base_quantity),
            image_url = COALESCE(excluded.image_url, catalog_reference.image_url),
            product_url = COALESCE(excluded.product_url, catalog_reference.product_url),
            category_path = COALESCE(excluded.category_path, catalog_reference.category_path),
            source = excluded.source,
            updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        """,
        (
            supermarket_slug,
            meta.external_id,
            meta.ean,
            meta.name,
            meta.brand,
            meta.unit,
            base_unit,
            base_quantity,
            meta.image_url,
            meta.product_url,
            meta.category_path,
            dedup_key,
            source,
        ),
    )


def apply_pdp_to_product(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    meta: PdpMetadata,
    *,
    category_id: int | None = None,
) -> PdpApplication:
    """Update missing metadata on a matched `products` row safely.

    Existing `ean` and `image_url` values are never overwritten. `category_id`
    is written only when the caller provides one, so each sync decides when a
    category replacement is acceptable.
    """
    product_id = int(row["id"])
    supermarket_id = int(row["supermarket_id"])
    new_ean = meta.ean if row["ean"] is None and meta.ean is not None else None
    new_image = (
        meta.image_url if row["image_url"] is None and meta.image_url is not None else None
    )
    new_sku = meta.sku_id if row["sku_id"] is None and meta.sku_id is not None else None
    new_brand = meta.brand if row["brand"] is None and meta.brand is not None else None
    new_category = (
        category_id
        if category_id is not None and row["category_id"] != category_id
        else None
    )

    new_external_id: str | None = None
    if row["external_id"] is None and meta.external_id is not None:
        conflict = conn.execute(
            """
            SELECT 1 FROM products
            WHERE supermarket_id = ? AND external_id = ? AND id != ?
            """,
            (supermarket_id, meta.external_id, product_id),
        ).fetchone()
        if conflict is None:
            new_external_id = meta.external_id

    updated = any(
        (new_ean, new_image, new_sku, new_brand, new_external_id, new_category)
    )
    if not updated:
        return PdpApplication(
            updated=False,
            ean_added=False,
            image_added=False,
            brand_added=False,
            category_added=False,
        )

    conn.execute(
        """
        UPDATE products
        SET ean = COALESCE(ean, ?),
            image_url = COALESCE(image_url, ?),
            sku_id = COALESCE(sku_id, ?),
            brand = COALESCE(brand, ?),
            external_id = COALESCE(external_id, ?),
            category_id = COALESCE(?, category_id),
            enrichment_status = CASE
                WHEN COALESCE(ean, ?) IS NOT NULL THEN 'matched'
                ELSE enrichment_status
            END,
            enriched_at = CASE
                WHEN COALESCE(ean, ?) IS NOT NULL
                    THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                ELSE enriched_at
            END,
            updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        WHERE id = ?
        """,
        (
            new_ean,
            new_image,
            new_sku,
            new_brand,
            new_external_id,
            new_category,
            new_ean,
            new_ean,
            product_id,
        ),
    )
    return PdpApplication(
        updated=True,
        ean_added=new_ean is not None,
        image_added=new_image is not None,
        brand_added=new_brand is not None,
        category_added=new_category is not None,
    )
