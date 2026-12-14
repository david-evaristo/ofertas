"""Transactional repositories for catalog writes and paginated read queries."""

import json
import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.domain.exceptions import PersistenceError
from app.domain.schemas import (
    BaseUnit,
    CategoryOut,
    CategoryWithCountOut,
    ComparisonMatchLevel,
    ComparisonMatchType,
    ComparisonOfferOut,
    OfferChannel,
    OfferIn,
    OfferOut,
    OfferSummaryOut,
    PaginatedResponse,
    PriceHistoryOut,
    PriceMode,
    ProductComparisonOut,
    ProductOut,
    RawExtraction,
    StoreOut,
    SupermarketOut,
)
from app.processing.categories import PLACEHOLDER_CATEGORY_SLUGS
from app.processing.measures import compute_unit_price, extract_measure, normalize_measure_pair

ComparisonSort = Literal["savings_pct_desc", "savings_desc", "min_price_asc"]
MatchLevelFilter = Literal["exact", "same_brand", "equivalent", "all"]
OfferSort = Literal["discount_desc", "price_asc"]
ScrapeRunStatus = Literal["running", "success", "partial", "failed"]

_SCRAPE_RUN_STATUSES = frozenset({"running", "success", "partial", "failed"})

_DEFAULT_LIMIT = 20
_DEFAULT_MAX_LIMIT = 100
_DEFAULT_HISTORY_LIMIT = 20

_PRODUCT_BASE_FROM = """
    FROM products p
    JOIN supermarkets s ON s.id = p.supermarket_id
    JOIN (
        SELECT
            ranked.*
        FROM (
            SELECT
                offers.*,
                ROW_NUMBER() OVER (
                    PARTITION BY offers.product_id
                    ORDER BY offers.current_price ASC, offers.id ASC
                ) AS offer_rank
            FROM offers
            WHERE offers.is_active = 1
        ) ranked
        WHERE ranked.offer_rank = 1
    ) o ON o.product_id = p.id
    LEFT JOIN categories c ON c.id = p.category_id
"""

_PRODUCT_SELECT = """
    SELECT
        p.id,
        p.supermarket_id,
        p.external_id,
        p.sku_id,
        p.ean,
        p.name,
        p.description,
        p.brand,
        p.unit,
        p.image_url,
        p.category_id,
        p.updated_at,
        s.slug AS supermarket_slug,
        s.name AS supermarket_name,
        c.name AS category_name,
        c.slug AS category_slug,
        o.id AS offer_id,
        o.store_id AS offer_store_id,
        o.channel AS offer_channel,
        o.campaign_key AS offer_campaign_key,
        o.store_scope AS offer_store_scope,
        o.current_price AS offer_current_price,
        o.previous_price AS offer_previous_price,
        o.club_price AS offer_club_price,
        o.club_type AS offer_club_type,
        o.requires_membership AS offer_requires_membership,
        o.limit_per_customer AS offer_limit_per_customer,
        o.discount_pct AS offer_discount_pct,
        o.valid_from AS offer_valid_from,
        o.valid_until AS offer_valid_until,
        o.confidence AS offer_confidence,
        o.needs_review AS offer_needs_review,
        o.review_reason AS offer_review_reason,
        o.is_active AS offer_is_active,
        o.source_url AS offer_source_url,
        o.collected_at AS offer_collected_at
    """

_OFFER_BASE_FROM = """
    FROM offers o
    JOIN products p ON p.id = o.product_id
    JOIN supermarkets s ON s.id = p.supermarket_id
    LEFT JOIN categories c ON c.id = p.category_id
"""

_SCRAPE_RUN_SELECT = """
    SELECT
        r.id,
        s.slug AS supermarket_slug,
        r.store_id,
        r.started_at,
        r.finished_at,
        r.status,
        r.items_found,
        r.items_new,
        r.items_updated,
        r.error
    """

def _build_comparison_ctes(
    *,
    price_mode: PriceMode = "best",
    match_level: MatchLevelFilter = "all",
    supermarkets: Sequence[str] | None = None,
    channel: OfferChannel | None = None,
    min_confidence: float = 0.75,
) -> tuple[str, list[object]]:
    """Build dynamic SQL CTEs and bound parameters for cross-supermarket comparisons."""
    effective_expr = (
        "COALESCE(offers.club_price, offers.current_price)"
        if price_mode == "best"
        else "offers.current_price"
    )
    membership_filter = "" if price_mode == "best" else "AND offers.requires_membership = 0"
    params: list[object] = []

    channel_filter = ""
    if channel is not None:
        channel_filter = "AND offers.channel = ?"
        params.append(channel)

    # Branch 1: exact EAN; Branch 2: exact canonical; Branch 3: same_brand; Branch 4: equivalent
    params.extend(
        (
            match_level,
            match_level,
            min_confidence,
            match_level,
            match_level,
            min_confidence,
            match_level,
            match_level,
            min_confidence,
            match_level,
            match_level,
        )
    )

    clean_supermarkets = [
        slug.strip() for slug in (supermarkets or ()) if slug and slug.strip()
    ]
    supermarket_filter = ""
    if clean_supermarkets:
        placeholders = ", ".join("?" for _ in clean_supermarkets)
        supermarket_filter = f"AND s.slug IN ({placeholders})"
        params.extend(clean_supermarkets)

    sql = f"""
        WITH best_product_offers AS (
            SELECT ranked.*
            FROM (
                SELECT
                    offers.*,
                    {effective_expr} AS effective_price,
                    ROW_NUMBER() OVER (
                        PARTITION BY offers.product_id
                        ORDER BY {effective_expr} ASC, offers.id ASC
                    ) AS offer_rank
                FROM offers
                WHERE offers.is_active = 1
                  {membership_filter}
                  {channel_filter}
            ) ranked
            WHERE ranked.offer_rank = 1
        ),
        group_candidates AS (
            SELECT
                'exact:ean:' || p.ean AS group_key,
                'exact' AS match_level,
                'ean' AS match_source,
                p.name AS group_display_name,
                NULL AS group_base_unit,
                1.0 AS match_score,
                p.id AS product_id
            FROM products p
            WHERE p.ean IS NOT NULL
              AND p.ean != ''
              AND (? = 'all' OR ? = 'exact')
            UNION ALL
            SELECT
                'exact:canonical:' || LOWER(TRIM(pn.canonical_brand)) || ':' || pn.canonical_item
                    || ':' || COALESCE(pn.canonical_variant, '') || ':' || pn.base_unit
                    || ':' || printf('%.3f', pn.base_quantity) AS group_key,
                'exact' AS match_level,
                'canonical' AS match_source,
                p.name AS group_display_name,
                pn.base_unit AS group_base_unit,
                pn.confidence AS match_score,
                p.id AS product_id
            FROM product_normalizations pn
            JOIN products p ON p.id = pn.product_id
            WHERE pn.canonical_brand IS NOT NULL
              AND TRIM(pn.canonical_brand) != ''
              AND pn.base_unit IS NOT NULL
              AND pn.base_quantity IS NOT NULL
              AND pn.confidence >= ?
              AND (? = 'all' OR ? = 'exact')
            UNION ALL
            SELECT
                'same_brand:' || LOWER(TRIM(pn.canonical_brand)) || ':' || pn.canonical_item
                    || ':' || pn.base_unit AS group_key,
                'same_brand' AS match_level,
                'canonical' AS match_source,
                pn.canonical_label || ' (' || TRIM(pn.canonical_brand) || ')' AS group_display_name,
                pn.base_unit AS group_base_unit,
                pn.confidence AS match_score,
                p.id AS product_id
            FROM product_normalizations pn
            JOIN products p ON p.id = pn.product_id
            WHERE pn.canonical_brand IS NOT NULL
              AND TRIM(pn.canonical_brand) != ''
              AND pn.base_unit IS NOT NULL
              AND pn.confidence >= ?
              AND (? = 'all' OR ? = 'same_brand')
            UNION ALL
            SELECT
                'equivalent:' || pn.canonical_item || ':' || pn.base_unit AS group_key,
                'equivalent' AS match_level,
                'canonical' AS match_source,
                pn.canonical_label AS group_display_name,
                pn.base_unit AS group_base_unit,
                pn.confidence AS match_score,
                p.id AS product_id
            FROM product_normalizations pn
            JOIN products p ON p.id = pn.product_id
            WHERE pn.base_unit IS NOT NULL
              AND pn.confidence >= ?
              AND (? = 'all' OR ? = 'equivalent')
        ),
        ranked_group_offers AS (
            SELECT
                gc.group_key,
                gc.match_level,
                gc.match_source,
                gc.group_display_name,
                gc.group_base_unit,
                MIN(gc.match_score) OVER (PARTITION BY gc.group_key) AS match_score,
                p.id AS product_id,
                p.supermarket_id,
                p.ean,
                p.name,
                p.brand,
                p.unit,
                p.image_url,
                p.category_id,
                COALESCE(pn.base_unit, p.base_unit) AS norm_base_unit,
                COALESCE(pn.base_quantity, p.base_quantity) AS norm_base_quantity,
                s.slug AS supermarket_slug,
                s.name AS supermarket_name,
                c.name AS category_name,
                c.slug AS category_slug,
                o.store_id,
                o.channel,
                o.campaign_key,
                o.store_scope,
                o.current_price,
                o.previous_price,
                o.club_price,
                o.club_type,
                o.requires_membership,
                o.effective_price,
                CASE
                    WHEN COALESCE(pn.base_quantity, p.base_quantity) IS NOT NULL
                         AND COALESCE(pn.base_quantity, p.base_quantity) > 0
                        THEN ROUND(
                            o.effective_price / COALESCE(pn.base_quantity, p.base_quantity),
                            2
                        )
                    ELSE NULL
                END AS norm_unit_price,
                CASE
                    WHEN gc.match_level IN ('same_brand', 'equivalent')
                         AND COALESCE(pn.base_quantity, p.base_quantity) IS NOT NULL
                         AND COALESCE(pn.base_quantity, p.base_quantity) > 0
                        THEN ROUND(
                            o.effective_price / COALESCE(pn.base_quantity, p.base_quantity),
                            2
                        )
                    ELSE o.effective_price
                END AS metric_price,
                o.limit_per_customer,
                o.discount_pct,
                o.valid_from,
                o.valid_until,
                o.confidence,
                o.needs_review,
                o.review_reason,
                o.source_url,
                o.collected_at,
                ROW_NUMBER() OVER (
                    PARTITION BY gc.group_key, p.supermarket_id
                    ORDER BY
                        CASE
                            WHEN gc.match_level IN ('same_brand', 'equivalent')
                                 AND COALESCE(pn.base_quantity, p.base_quantity) IS NOT NULL
                                 AND COALESCE(pn.base_quantity, p.base_quantity) > 0
                                THEN ROUND(
                                    o.effective_price / COALESCE(pn.base_quantity, p.base_quantity),
                                    2
                                )
                            ELSE o.effective_price
                        END ASC,
                        o.effective_price ASC,
                        p.id ASC
                ) AS market_rank
            FROM group_candidates gc
            JOIN products p ON p.id = gc.product_id
            JOIN supermarkets s ON s.id = p.supermarket_id
            JOIN best_product_offers o ON o.product_id = p.id
            LEFT JOIN categories c ON c.id = p.category_id
            LEFT JOIN product_normalizations pn ON pn.product_id = p.id
            WHERE 1 = 1
              {supermarket_filter}
        ),
        filtered_supermarket_groups AS (
            SELECT *
            FROM ranked_group_offers
            WHERE market_rank = 1
        )
    """
    return sql, params

_OFFER_SELECT = """
    SELECT
        o.id,
        o.product_id,
        o.store_id,
        o.channel,
        o.campaign_key,
        o.store_scope,
        o.current_price,
        o.previous_price,
        o.club_price,
        o.club_type,
        o.requires_membership,
        o.limit_per_customer,
        o.discount_pct,
        o.valid_from,
        o.valid_until,
        o.campaign_tags,
        o.confidence,
        o.needs_review,
        o.review_reason,
        o.is_active,
        o.source_url,
        o.collected_at,
        p.name AS product_name,
        p.brand AS brand,
        p.unit AS unit,
        p.image_url AS image_url,
        c.name AS category_name,
        c.slug AS category_slug,
        s.slug AS supermarket_slug,
        s.name AS supermarket_name
    """


@dataclass(frozen=True)
class OfferUpsertResult:
    """Outcome of persisting a single normalized offer."""

    product_id: int
    offer_id: int
    product_created: bool
    offer_created: bool
    price_recorded: bool


@dataclass(frozen=True)
class ScrapeRunRecord:
    """Audit record describing one collector execution."""

    id: int
    supermarket_slug: str
    store_id: int | None
    started_at: str
    finished_at: str | None
    status: ScrapeRunStatus
    items_found: int
    items_new: int
    items_updated: int
    error: str | None


def _now_iso() -> str:
    """Return the current UTC time formatted like the schema defaults."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _isoformat(value: datetime | None) -> str | None:
    """Serialize an optional datetime for storage in a TEXT column."""
    return None if value is None else value.isoformat()


def _decimal(value: object) -> Decimal:
    """Convert a SQLite REAL value into a rounded `Decimal`."""
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _limit(limit: int, max_limit: int = _DEFAULT_MAX_LIMIT) -> int:
    """Clamp a page size into the accepted range."""
    return min(max(1, limit), max_limit)


def _offset(offset: int) -> int:
    """Clamp a page offset to a non-negative value."""
    return max(0, offset)


def _like_pattern(query: str | None) -> str | None:
    """Build a case-insensitive substring pattern or return None when empty."""
    if query is None:
        return None
    stripped = query.strip()
    return f"%{stripped}%" if stripped else None


def _page(
    conn: sqlite3.Connection,
    select_sql: str,
    count_from_sql: str,
    where_sql: str,
    where_params: Sequence[object],
    order_sql: str,
    limit: int,
    offset: int,
) -> tuple[list[sqlite3.Row], int]:
    """Execute a filtered page query and return its rows plus the total count."""
    total = conn.execute(
        f"SELECT COUNT(*) AS total {count_from_sql} {where_sql}",
        where_params,
    ).fetchone()["total"]

    rows = conn.execute(
        f"{select_sql} {where_sql} {order_sql} LIMIT ? OFFSET ?",
        (*where_params, limit, offset),
    ).fetchall()
    return list(rows), total


def _product_from_row(row: sqlite3.Row) -> ProductOut:
    """Convert a joined product row into a `ProductOut` instance."""
    category = None
    if row["category_id"] is not None:
        category = CategoryOut(
            id=row["category_id"],
            name=row["category_name"],
            slug=row["category_slug"],
        )

    active_offer = None
    if row["offer_id"] is not None:
        active_offer = OfferSummaryOut(
            id=row["offer_id"],
            store_id=row["offer_store_id"],
            channel=row["offer_channel"],
            campaign_key=row["offer_campaign_key"],
            store_scope=row["offer_store_scope"],
            current_price=_decimal(row["offer_current_price"]),
            previous_price=(
                None
                if row["offer_previous_price"] is None
                else _decimal(row["offer_previous_price"])
            ),
            club_price=(
                None if row["offer_club_price"] is None else _decimal(row["offer_club_price"])
            ),
            club_type=row["offer_club_type"],
            requires_membership=bool(row["offer_requires_membership"]),
            limit_per_customer=row["offer_limit_per_customer"],
            discount_pct=(
                None if row["offer_discount_pct"] is None else _decimal(row["offer_discount_pct"])
            ),
            valid_from=row["offer_valid_from"],
            valid_until=row["offer_valid_until"],
            confidence=row["offer_confidence"],
            needs_review=bool(row["offer_needs_review"]),
            review_reason=row["offer_review_reason"],
            is_active=bool(row["offer_is_active"]),
            source_url=row["offer_source_url"],
            collected_at=row["offer_collected_at"],
        )

    return ProductOut(
        id=row["id"],
        supermarket_id=row["supermarket_id"],
        supermarket_slug=row["supermarket_slug"],
        supermarket_name=row["supermarket_name"],
        external_id=row["external_id"],
        sku_id=row["sku_id"],
        ean=row["ean"],
        name=row["name"],
        description=row["description"],
        brand=row["brand"],
        unit=row["unit"],
        image_url=row["image_url"],
        category=category,
        active_offer=active_offer,
        updated_at=row["updated_at"],
    )


def _offer_from_row(row: sqlite3.Row) -> OfferOut:
    """Convert a joined offer row into an `OfferOut` instance."""
    return OfferOut(
        id=row["id"],
        product_id=row["product_id"],
        product_name=row["product_name"],
        brand=row["brand"],
        unit=row["unit"],
        image_url=row["image_url"],
        category_name=row["category_name"],
        category_slug=row["category_slug"],
        supermarket_slug=row["supermarket_slug"],
        supermarket_name=row["supermarket_name"],
        store_id=row["store_id"],
        channel=row["channel"],
        campaign_key=row["campaign_key"],
        store_scope=row["store_scope"],
        current_price=_decimal(row["current_price"]),
        previous_price=(
            None if row["previous_price"] is None else _decimal(row["previous_price"])
        ),
        club_price=None if row["club_price"] is None else _decimal(row["club_price"]),
        club_type=row["club_type"],
        requires_membership=bool(row["requires_membership"]),
        limit_per_customer=row["limit_per_customer"],
        discount_pct=(
            None if row["discount_pct"] is None else _decimal(row["discount_pct"])
        ),
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
        confidence=row["confidence"],
        needs_review=bool(row["needs_review"]),
        review_reason=row["review_reason"],
        is_active=bool(row["is_active"]),
        source_url=row["source_url"],
        collected_at=row["collected_at"],
    )


def _comparison_offer_from_row(
    row: sqlite3.Row,
    *,
    price_mode: PriceMode = "best",
) -> ComparisonOfferOut:
    """Convert a grouped supermarket row into a `ComparisonOfferOut`."""
    current_price = _decimal(row["current_price"])
    club_price = None if row["club_price"] is None else _decimal(row["club_price"])
    requires_membership = bool(row["requires_membership"])
    if price_mode == "best":
        effective_price = club_price if club_price is not None else current_price
        price_is_club = club_price is not None or requires_membership
    else:
        effective_price = current_price
        price_is_club = False

    measure = normalize_measure_pair(row["norm_base_unit"], row["norm_base_quantity"])
    if measure is None:
        measure = extract_measure(str(row["name"]), str(row["unit"]))
    base_unit: BaseUnit | None = measure.base_unit if measure is not None else None
    base_quantity: Decimal | None = measure.base_quantity if measure is not None else None
    unit_price = compute_unit_price(effective_price, base_quantity)

    return ComparisonOfferOut(
        supermarket_id=row["supermarket_id"],
        supermarket_slug=row["supermarket_slug"],
        supermarket_name=row["supermarket_name"],
        product_id=row["product_id"],
        product_name=row["name"],
        brand=row["brand"],
        unit=row["unit"],
        store_id=row["store_id"],
        channel=row["channel"],
        campaign_key=row["campaign_key"],
        store_scope=row["store_scope"],
        current_price=current_price,
        previous_price=(
            None if row["previous_price"] is None else _decimal(row["previous_price"])
        ),
        club_price=club_price,
        club_type=row["club_type"],
        requires_membership=requires_membership,
        effective_price=effective_price,
        price_is_club=price_is_club,
        base_unit=base_unit,
        base_quantity=base_quantity,
        unit_price=unit_price,
        limit_per_customer=row["limit_per_customer"],
        discount_pct=(
            None if row["discount_pct"] is None else _decimal(row["discount_pct"])
        ),
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
        confidence=row["confidence"],
        needs_review=bool(row["needs_review"]),
        review_reason=row["review_reason"],
        source_url=row["source_url"],
        collected_at=row["collected_at"],
    )


def _offer_metric(offer: ComparisonOfferOut, comparison_unit: BaseUnit | None) -> Decimal:
    """Return the comparable price metric for an offer inside its group."""
    if comparison_unit is not None and offer.unit_price is not None:
        return offer.unit_price
    if offer.effective_price is not None:
        return offer.effective_price
    return offer.current_price


def _build_comparison_group(
    rows: Sequence[sqlite3.Row],
    *,
    price_mode: PriceMode = "best",
) -> ProductComparisonOut:
    """Aggregate supermarket rows for one group into a `ProductComparisonOut`."""
    first_row = rows[0]
    match_level: ComparisonMatchLevel = first_row["match_level"]
    match_source: ComparisonMatchType = first_row["match_source"]
    match_score = float(first_row["match_score"])
    group_base_unit: BaseUnit | None = first_row["group_base_unit"]

    raw_offers = [_comparison_offer_from_row(row, price_mode=price_mode) for row in rows]
    comparison_unit: BaseUnit | None = None
    if (
        match_level in {"same_brand", "equivalent"}
        and group_base_unit is not None
        and all(o.base_unit == group_base_unit and o.unit_price is not None for o in raw_offers)
    ):
        comparison_unit = group_base_unit

    offers = sorted(
        raw_offers,
        key=lambda offer: (
            float(_offer_metric(offer, comparison_unit)),
            float(offer.effective_price or offer.current_price),
            offer.supermarket_slug,
        ),
    )

    ordered_rows = sorted(
        rows,
        key=lambda row: (float(row["metric_price"]), str(row["supermarket_slug"])),
    )
    representative = min(
        ordered_rows,
        key=lambda row: (
            row["brand"] is None,
            row["image_url"] is None,
            float(row["metric_price"]),
            int(row["product_id"]),
        ),
    )
    category_row = next(
        (row for row in (representative, *ordered_rows) if row["category_id"] is not None),
        None,
    )
    category = (
        None
        if category_row is None
        else CategoryOut(
            id=category_row["category_id"],
            name=category_row["category_name"],
            slug=category_row["category_slug"],
        )
    )

    min_price = _offer_metric(offers[0], comparison_unit)
    max_price = _offer_metric(offers[-1], comparison_unit)
    savings_amount = (max_price - min_price).quantize(Decimal("0.01"))
    savings_pct = (
        Decimal("0.00")
        if max_price <= min_price
        else (((max_price - min_price) / max_price) * Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    )

    display_name = (
        str(first_row["group_display_name"])
        if match_level in {"same_brand", "equivalent"}
        else str(representative["name"])
    )

    return ProductComparisonOut(
        ean=representative["ean"] if match_level == "exact" else None,
        match_type=match_source,
        match_level=match_level,
        match_score=match_score,
        price_mode=price_mode,
        comparison_unit=comparison_unit,
        name=display_name,
        brand=None if match_level == "equivalent" else representative["brand"],
        unit=(
            comparison_unit
            if comparison_unit is not None
            else str(representative["unit"])
        ),
        image_url=representative["image_url"],
        category=category,
        supermarket_count=len(offers),
        min_price=min_price,
        max_price=max_price,
        savings_amount=savings_amount,
        savings_pct=savings_pct,
        best_supermarket_slug=offers[0].supermarket_slug,
        offers=offers,
    )


class SupermarketRepository:
    """Read and upsert supermarkets."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Store the SQLite connection used by every operation."""
        self._conn = conn

    def upsert(self, slug: str, name: str, website: str, city: str) -> int:
        """Insert a supermarket or update the row with the same slug."""
        row = self._conn.execute(
            """
            INSERT INTO supermarkets (slug, name, website, city)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (slug) DO UPDATE SET
                name = excluded.name,
                website = excluded.website,
                city = excluded.city
            RETURNING id
            """,
            (slug, name, website, city),
        ).fetchone()
        return int(row["id"])

    def get_by_slug(self, slug: str) -> SupermarketOut | None:
        """Return a supermarket by slug, or None when it does not exist."""
        row = self._conn.execute(
            "SELECT id, slug, name, website, city FROM supermarkets WHERE slug = ?",
            (slug,),
        ).fetchone()
        return None if row is None else SupermarketOut.model_validate(dict(row))

    def list_all(self) -> list[SupermarketOut]:
        """Return every supermarket ordered by name."""
        rows = self._conn.execute(
            "SELECT id, slug, name, website, city FROM supermarkets ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [SupermarketOut.model_validate(dict(row)) for row in rows]


class StoreRepository:
    """Read and upsert stores (regional CEP-based units)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Store the SQLite connection used by every operation."""
        self._conn = conn

    def upsert(
        self,
        supermarket_id: int,
        region_key: str,
        name: str,
        city: str,
    ) -> int:
        """Insert a store or update the row with the same supermarket and region."""
        row = self._conn.execute(
            """
            INSERT INTO stores (supermarket_id, name, city, region_key)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (supermarket_id, region_key) DO UPDATE SET
                name = excluded.name,
                city = excluded.city
            RETURNING id
            """,
            (supermarket_id, name, city, region_key),
        ).fetchone()
        return int(row["id"])

    def get_by_region_key(self, supermarket_id: int, region_key: str) -> StoreOut | None:
        """Return a store by supermarket and region key, or None when absent."""
        row = self._conn.execute(
            """
            SELECT id, supermarket_id, name, city, region_key
            FROM stores
            WHERE supermarket_id = ? AND region_key = ?
            """,
            (supermarket_id, region_key),
        ).fetchone()
        return None if row is None else StoreOut.model_validate(dict(row))

    def list_by_supermarket(self, supermarket_id: int) -> list[StoreOut]:
        """Return every store of a supermarket ordered by name."""
        rows = self._conn.execute(
            """
            SELECT id, supermarket_id, name, city, region_key
            FROM stores
            WHERE supermarket_id = ?
            ORDER BY name COLLATE NOCASE
            """,
            (supermarket_id,),
        ).fetchall()
        return [StoreOut.model_validate(dict(row)) for row in rows]


class CategoryRepository:
    """Read and upsert normalized categories."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Store the SQLite connection used by every operation."""
        self._conn = conn

    def upsert(self, name: str, slug: str) -> int:
        """Insert a category or update the row with the same slug."""
        row = self._conn.execute(
            """
            INSERT INTO categories (name, slug)
            VALUES (?, ?)
            ON CONFLICT (slug) DO UPDATE SET name = excluded.name
            RETURNING id
            """,
            (name, slug),
        ).fetchone()
        return int(row["id"])

    def list_all(self) -> list[CategoryOut]:
        """Return every category ordered by name."""
        rows = self._conn.execute(
            "SELECT id, name, slug FROM categories ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [CategoryOut.model_validate(dict(row)) for row in rows]

    def list_with_offer_counts(
        self,
        *,
        only_comparable: bool = False,
        supermarkets: Sequence[str] | None = None,
        min_supermarkets: int = 2,
        match_level: MatchLevelFilter = "all",
        price_mode: PriceMode = "best",
        channel: OfferChannel | None = None,
    ) -> list[CategoryWithCountOut]:
        """Return categories with the number of active offers linked to each one.

        When ``only_comparable`` is true, restrict the result to categories that
        contain at least one comparison group shared by ``min_supermarkets``
        distinct supermarkets.
        """
        if only_comparable:
            ctes, params = _build_comparison_ctes(
                price_mode=price_mode,
                match_level=match_level,
                supermarkets=supermarkets,
                channel=channel,
            )
            rows = self._conn.execute(
                f"""
                {ctes},
                comparable_groups AS (
                    SELECT group_key
                    FROM filtered_supermarket_groups
                    GROUP BY group_key
                    HAVING COUNT(*) >= ?
                       AND (
                           MAX(match_source) != 'canonical'
                           OR MAX(match_level) != 'exact'
                           OR COUNT(DISTINCT CASE WHEN ean IS NOT NULL AND ean != '' THEN ean END)
                              <= 1
                       )
                ),
                comparable_categories AS (
                    SELECT DISTINCT category_id
                    FROM filtered_supermarket_groups
                    WHERE category_id IS NOT NULL
                      AND group_key IN (SELECT group_key FROM comparable_groups)
                )
                SELECT
                    c.id,
                    c.name,
                    c.slug,
                    COUNT(o.id) AS offer_count
                FROM categories c
                JOIN comparable_categories cc ON cc.category_id = c.id
                LEFT JOIN products p ON p.category_id = c.id
                LEFT JOIN offers o ON o.product_id = p.id AND o.is_active = 1
                GROUP BY c.id, c.name, c.slug
                ORDER BY c.name COLLATE NOCASE
                """,
                (*params, max(2, min_supermarkets)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT
                    c.id,
                    c.name,
                    c.slug,
                    COUNT(o.id) AS offer_count
                FROM categories c
                LEFT JOIN products p ON p.category_id = c.id
                LEFT JOIN offers o ON o.product_id = p.id AND o.is_active = 1
                GROUP BY c.id, c.name, c.slug
                ORDER BY c.name COLLATE NOCASE
                """
            ).fetchall()
        return [CategoryWithCountOut.model_validate(dict(row)) for row in rows]


class ProductRepository:
    """Persist normalized offers and query products with their active offer."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Store the SQLite connection used by every operation."""
        self._conn = conn

    def upsert_offer(
        self,
        offer: OfferIn,
        *,
        supermarket_id: int | None = None,
        store_id: int | None = None,
        store_id_resolved: bool = False,
        store_ids: Sequence[int] | None = None,
        category_cache: dict[str, int] | None = None,
        product_cache: dict[tuple[str, str], int] | None = None,
    ) -> OfferUpsertResult:
        """Persist an offer, keeping one active offer per product, store, and campaign.

        When the offer content changes, the previous active offer is
        deactivated, a new active offer is inserted, and a price history row is
        recorded. Repeated content only refreshes `collected_at`.

        Optional pre-resolved IDs and caches avoid repeated lookups when
        ingesting many offers in the same run.
        """
        if supermarket_id is None:
            supermarket_id = self._resolve_supermarket(offer.supermarket_slug)
        if not store_id_resolved:
            store_id = self._resolve_store(supermarket_id, offer.store_region_key)

        resolved_store_ids: list[int] | None = None
        if store_ids is not None:
            resolved_store_ids = list(dict.fromkeys(int(sid) for sid in store_ids))
        elif offer.store_region_keys:
            resolved_store_ids = []
            for key in offer.store_region_keys:
                resolved = self._resolve_store(supermarket_id, key)
                if resolved is not None and resolved not in resolved_store_ids:
                    resolved_store_ids.append(resolved)

        category_id = self._upsert_category_cached(
            offer.category_name, offer.category_slug, category_cache
        )

        product_id, product_created = self._upsert_product(
            supermarket_id,
            category_id,
            offer,
            product_cache=product_cache,
        )
        result = self._upsert_offer_row(product_id, store_id, product_created, offer)
        if resolved_store_ids is not None:
            self._sync_offer_stores(result.offer_id, resolved_store_ids)
        return result

    def list_products(
        self,
        *,
        q: str | None = None,
        category: str | None = None,
        supermarket: str | None = None,
        channel: OfferChannel | None = None,
        min_price: Decimal | float | None = None,
        max_price: Decimal | float | None = None,
        only_discounted: bool = False,
        limit: int = _DEFAULT_LIMIT,
        offset: int = 0,
    ) -> PaginatedResponse[ProductOut]:
        """Return products that have an active offer, with dynamic filters."""
        where, params = self._product_filters(
            q=q,
            category=category,
            supermarket=supermarket,
            channel=channel,
            min_price=min_price,
            max_price=max_price,
            only_discounted=only_discounted,
        )
        page_limit = _limit(limit)
        page_offset = _offset(offset)

        rows, total = _page(
            self._conn,
            f"{_PRODUCT_SELECT} {_PRODUCT_BASE_FROM}",
            _PRODUCT_BASE_FROM,
            where,
            params,
            "ORDER BY p.name COLLATE NOCASE, p.id",
            page_limit,
            page_offset,
        )
        return PaginatedResponse[ProductOut](
            items=[_product_from_row(row) for row in rows],
            total=total,
            limit=page_limit,
            offset=page_offset,
        )

    def get_product(self, product_id: int) -> ProductOut | None:
        """Return a product with its category and best active offer, if any."""
        row = self._conn.execute(
            f"""
            {_PRODUCT_SELECT}
            FROM products p
            JOIN supermarkets s ON s.id = p.supermarket_id
            LEFT JOIN (
                SELECT
                    ranked.*
                FROM (
                    SELECT
                        offers.*,
                        ROW_NUMBER() OVER (
                            PARTITION BY offers.product_id
                            ORDER BY offers.current_price ASC, offers.id ASC
                        ) AS offer_rank
                    FROM offers
                    WHERE offers.is_active = 1
                ) ranked
                WHERE ranked.offer_rank = 1
            ) o ON o.product_id = p.id
            LEFT JOIN categories c ON c.id = p.category_id
            WHERE p.id = ?
            """,
            (product_id,),
        ).fetchone()
        return None if row is None else _product_from_row(row)

    def list_product_comparisons(
        self,
        *,
        q: str | None = None,
        category: str | None = None,
        supermarkets: Sequence[str] | None = None,
        min_supermarkets: int = 2,
        match_level: MatchLevelFilter = "all",
        price_mode: PriceMode = "best",
        channel: OfferChannel | None = None,
        sort: ComparisonSort = "savings_pct_desc",
        limit: int = _DEFAULT_LIMIT,
        offset: int = 0,
    ) -> PaginatedResponse[ProductComparisonOut]:
        """List matched products dynamically across supermarkets."""
        ctes, base_params = _build_comparison_ctes(
            price_mode=price_mode,
            match_level=match_level,
            supermarkets=supermarkets,
            channel=channel,
        )
        having_clauses = [
            "COUNT(*) >= ?",
            (
                "("
                "MAX(match_source) != 'canonical' "
                "OR MAX(match_level) != 'exact' "
                "OR COUNT(DISTINCT CASE WHEN ean IS NOT NULL AND ean != '' THEN ean END) <= 1"
                ")"
            ),
        ]
        having_params: list[object] = [max(1, min_supermarkets)]

        pattern = _like_pattern(q)
        if pattern is not None:
            exact_query = q.strip() if q else ""
            having_clauses.append(
                "MAX(CASE WHEN ("
                "name LIKE ? COLLATE NOCASE "
                "OR group_display_name LIKE ? COLLATE NOCASE "
                "OR brand LIKE ? COLLATE NOCASE "
                "OR ean = ?"
                ") THEN 1 ELSE 0 END) = 1"
            )
            having_params.extend((pattern, pattern, pattern, exact_query))

        if category:
            having_clauses.append(
                "MAX(CASE WHEN category_slug = ? THEN 1 ELSE 0 END) = 1"
            )
            having_params.append(category)

        having_sql = " AND ".join(having_clauses)
        dedup_clause = (
            """
            deduped_groups AS (
                SELECT
                    *,
                    ROW_NUMBER() OVER (
                        PARTITION BY member_sig
                        ORDER BY
                            CASE match_level
                                WHEN 'exact' THEN 0
                                WHEN 'same_brand' THEN 1
                                ELSE 2
                            END ASC,
                            CASE match_source WHEN 'ean' THEN 0 ELSE 1 END ASC,
                            group_key ASC
                    ) AS sig_rank
                FROM raw_eligible_groups
            ),
            eligible_groups AS (
                SELECT * FROM deduped_groups WHERE sig_rank = 1
            )
            """
            if match_level == "all"
            else "eligible_groups AS (SELECT * FROM raw_eligible_groups)"
        )

        eligible_cte = f"""
            {ctes},
            raw_eligible_groups AS (
                SELECT
                    group_key,
                    MAX(match_level) AS match_level,
                    MAX(match_source) AS match_source,
                    GROUP_CONCAT(product_id ORDER BY product_id) AS member_sig,
                    COUNT(*) AS supermarket_count,
                    MIN(metric_price) AS min_price,
                    MAX(metric_price) AS max_price,
                    MAX(metric_price) - MIN(metric_price) AS savings_amount,
                    CASE
                        WHEN MAX(metric_price) > 0
                            THEN (
                                (MAX(metric_price) - MIN(metric_price)) / MAX(metric_price)
                            ) * 100.0
                        ELSE 0.0
                    END AS savings_pct
                FROM filtered_supermarket_groups
                GROUP BY group_key
                HAVING {having_sql}
            ),
            {dedup_clause}
        """
        all_params = [*base_params, *having_params]

        total = self._conn.execute(
            f"{eligible_cte} SELECT COUNT(*) AS total FROM eligible_groups",
            all_params,
        ).fetchone()["total"]

        page_limit = _limit(limit)
        page_offset = _offset(offset)
        order_by = {
            "savings_pct_desc": (
                "savings_pct DESC, savings_amount DESC, min_price ASC, group_key ASC"
            ),
            "savings_desc": (
                "savings_amount DESC, savings_pct DESC, min_price ASC, group_key ASC"
            ),
            "min_price_asc": "min_price ASC, savings_pct DESC, group_key ASC",
        }[sort]

        group_rows = self._conn.execute(
            f"{eligible_cte} SELECT group_key FROM eligible_groups "
            f"ORDER BY {order_by} LIMIT ? OFFSET ?",
            (*all_params, page_limit, page_offset),
        ).fetchall()
        page_keys = [str(row["group_key"]) for row in group_rows]
        if not page_keys:
            return PaginatedResponse[ProductComparisonOut](
                items=[],
                total=total,
                limit=page_limit,
                offset=page_offset,
            )

        key_placeholders = ", ".join("?" for _ in page_keys)
        detail_rows = self._conn.execute(
            f"""
            {ctes}
            SELECT *
            FROM filtered_supermarket_groups
            WHERE group_key IN ({key_placeholders})
            ORDER BY metric_price ASC, supermarket_slug ASC
            """,
            (*base_params, *page_keys),
        ).fetchall()

        grouped: dict[str, list[sqlite3.Row]] = {key: [] for key in page_keys}
        for row in detail_rows:
            grouped[str(row["group_key"])].append(row)

        items = [
            _build_comparison_group(grouped[key], price_mode=price_mode)
            for key in page_keys
            if grouped[key]
        ]
        return PaginatedResponse[ProductComparisonOut](
            items=items,
            total=total,
            limit=page_limit,
            offset=page_offset,
        )

    def compare_product(
        self,
        product_id: int,
        *,
        match_level: MatchLevelFilter = "all",
        price_mode: PriceMode = "best",
        channel: OfferChannel | None = None,
    ) -> ProductComparisonOut | None:
        """Compare a product's active offer dynamically against other supermarkets."""
        product = self.get_product(product_id)
        if product is None or product.active_offer is None:
            return None

        ctes, base_params = _build_comparison_ctes(
            price_mode=price_mode,
            match_level=match_level,
            channel=channel,
        )

        # Pick the strongest group (exact -> same_brand -> equivalent) containing this product
        target_row = self._conn.execute(
            f"""
            {ctes}
            SELECT group_key
            FROM filtered_supermarket_groups
            WHERE product_id = ?
            ORDER BY
                CASE match_level
                    WHEN 'exact' THEN 0
                    WHEN 'same_brand' THEN 1
                    ELSE 2
                END ASC,
                CASE match_source WHEN 'ean' THEN 0 ELSE 1 END ASC,
                group_key ASC
            LIMIT 1
            """,
            (*base_params, product_id),
        ).fetchone()

        if target_row is not None:
            rows = self._conn.execute(
                f"""
                {ctes}
                SELECT *
                FROM filtered_supermarket_groups
                WHERE group_key = ?
                ORDER BY metric_price ASC, supermarket_slug ASC
                """,
                (*base_params, target_row["group_key"]),
            ).fetchall()
            if rows:
                return _build_comparison_group(rows, price_mode=price_mode)

        active = product.active_offer
        effective_price = (
            active.club_price
            if price_mode == "best" and active.club_price is not None
            else active.current_price
        )
        price_is_club = price_mode == "best" and (
            active.club_price is not None or active.requires_membership
        )
        measure = extract_measure(product.name, product.unit)
        unit_price = (
            compute_unit_price(effective_price, measure.base_quantity)
            if measure is not None
            else None
        )
        offer = ComparisonOfferOut(
            supermarket_id=product.supermarket_id,
            supermarket_slug=product.supermarket_slug,
            supermarket_name=product.supermarket_name,
            product_id=product.id,
            product_name=product.name,
            brand=product.brand,
            unit=product.unit,
            store_id=active.store_id,
            channel=active.channel,
            campaign_key=active.campaign_key,
            store_scope=active.store_scope,
            current_price=active.current_price,
            previous_price=active.previous_price,
            club_price=active.club_price,
            club_type=active.club_type,
            requires_membership=active.requires_membership,
            effective_price=effective_price,
            price_is_club=price_is_club,
            base_unit=measure.base_unit if measure is not None else None,
            base_quantity=measure.base_quantity if measure is not None else None,
            unit_price=unit_price,
            limit_per_customer=active.limit_per_customer,
            discount_pct=active.discount_pct,
            valid_from=active.valid_from,
            valid_until=active.valid_until,
            confidence=active.confidence,
            needs_review=active.needs_review,
            review_reason=active.review_reason,
            source_url=active.source_url,
            collected_at=active.collected_at,
        )
        return ProductComparisonOut(
            ean=product.ean,
            match_type="ean",
            match_level="exact",
            match_score=1.0,
            price_mode=price_mode,
            comparison_unit=None,
            name=product.name,
            brand=product.brand,
            unit=product.unit,
            image_url=product.image_url,
            category=product.category,
            supermarket_count=1,
            min_price=effective_price,
            max_price=effective_price,
            savings_amount=Decimal("0.00"),
            savings_pct=Decimal("0.00"),
            best_supermarket_slug=offer.supermarket_slug,
            offers=[offer],
        )

    def list_price_history(
        self, product_id: int, limit: int = _DEFAULT_HISTORY_LIMIT
    ) -> list[PriceHistoryOut]:
        """Return the most recent price history rows for a product."""
        rows = self._conn.execute(
            """
            SELECT id, product_id, store_id, channel, current_price, previous_price,
                   club_price, requires_membership, collected_at
            FROM price_history
            WHERE product_id = ?
            ORDER BY collected_at DESC, id DESC
            LIMIT ?
            """,
            (product_id, _limit(limit)),
        ).fetchall()
        return [
            PriceHistoryOut(
                id=row["id"],
                product_id=row["product_id"],
                store_id=row["store_id"],
                channel=row["channel"],
                current_price=_decimal(row["current_price"]),
                previous_price=(
                    None if row["previous_price"] is None else _decimal(row["previous_price"])
                ),
                club_price=(
                    None if row["club_price"] is None else _decimal(row["club_price"])
                ),
                requires_membership=bool(row["requires_membership"]),
                collected_at=row["collected_at"],
            )
            for row in rows
        ]

    def deactivate_missing_offers(
        self,
        supermarket_id: int,
        store_id: int | None,
        seen_product_ids: Collection[int],
        *,
        channel: OfferChannel = "online",
        campaign_key: str | None = None,
    ) -> int:
        """Deactivate active offers absent from a collection run.

        The scope is one supermarket, store, channel, and optional campaign key.
        Passing an empty collection deactivates every active offer in that scope.
        """
        base_sql = """
            UPDATE offers
            SET is_active = 0
            WHERE is_active = 1
              AND store_id IS ?
              AND channel = ?
              AND campaign_key IS ?
              AND product_id IN (
                  SELECT id FROM products WHERE supermarket_id = ?
              )
        """
        params: list[object] = [store_id, channel, campaign_key, supermarket_id]

        seen_ids = list(dict.fromkeys(int(pid) for pid in seen_product_ids))
        if not seen_ids:
            cursor = self._conn.execute(base_sql, params)
            return cursor.rowcount

        self._conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS seen_products (product_id INTEGER PRIMARY KEY)"
        )
        self._conn.execute("DELETE FROM seen_products")
        chunk_size = 500
        for start in range(0, len(seen_ids), chunk_size):
            chunk = seen_ids[start : start + chunk_size]
            self._conn.executemany(
                "INSERT OR IGNORE INTO seen_products (product_id) VALUES (?)",
                [(product_id,) for product_id in chunk],
            )

        sql = (
            base_sql
            + """
              AND product_id NOT IN (SELECT product_id FROM seen_products)
            """
        )
        cursor = self._conn.execute(sql, params)
        self._conn.execute("DELETE FROM seen_products")
        return cursor.rowcount

    def deactivate_expired_offers(
        self,
        supermarket_id: int | None = None,
        *,
        channel: OfferChannel | None = "physical",
        now: datetime | None = None,
    ) -> int:
        """Deactivate active offers whose `valid_until` timestamp is in the past."""
        cutoff = _now_iso() if now is None else _isoformat(now)
        clauses = ["is_active = 1", "valid_until IS NOT NULL", "valid_until < ?"]
        params: list[object] = [cutoff]
        if channel is not None:
            clauses.append("channel = ?")
            params.append(channel)
        if supermarket_id is not None:
            clauses.append("product_id IN (SELECT id FROM products WHERE supermarket_id = ?)")
            params.append(supermarket_id)

        sql = "UPDATE offers SET is_active = 0 WHERE " + " AND ".join(clauses)
        cursor = self._conn.execute(sql, params)
        return cursor.rowcount

    def list_offer_store_ids(self, offer_id: int) -> list[int]:
        """Return store IDs associated with an offer via `offer_stores`."""
        rows = self._conn.execute(
            "SELECT store_id FROM offer_stores WHERE offer_id = ? ORDER BY store_id ASC",
            (offer_id,),
        ).fetchall()
        return [int(row["store_id"]) for row in rows]

    def _sync_offer_stores(self, offer_id: int, store_ids: Sequence[int]) -> None:
        """Replace `offer_stores` links for the given offer."""
        self._conn.execute("DELETE FROM offer_stores WHERE offer_id = ?", (offer_id,))
        if store_ids:
            self._conn.executemany(
                "INSERT OR IGNORE INTO offer_stores (offer_id, store_id) VALUES (?, ?)",
                [(offer_id, int(store_id)) for store_id in store_ids],
            )

    def _resolve_supermarket(self, slug: str) -> int:
        """Return a supermarket id by slug or raise a persistence error."""
        row = self._conn.execute(
            "SELECT id FROM supermarkets WHERE slug = ?", (slug,)
        ).fetchone()
        if row is None:
            raise PersistenceError(f"Supermarket not found: {slug!r}")
        return int(row["id"])

    def _resolve_store(self, supermarket_id: int, region_key: str | None) -> int | None:
        """Return the store id for a region key, validating it when provided."""
        if region_key is None:
            return None

        row = self._conn.execute(
            "SELECT id FROM stores WHERE supermarket_id = ? AND region_key = ?",
            (supermarket_id, region_key),
        ).fetchone()
        if row is None:
            raise PersistenceError(
                f"Store not found for supermarket {supermarket_id} and region {region_key!r}"
            )
        return int(row["id"])

    def _upsert_category_cached(
        self,
        name: str,
        slug: str,
        cache: dict[str, int] | None,
    ) -> int:
        """Return a category id, reusing a per-run cache when provided."""
        if cache is not None and slug in cache:
            return cache[slug]
        category_id = CategoryRepository(self._conn).upsert(name, slug)
        if cache is not None:
            cache[slug] = category_id
        return category_id

    def _remember_product(
        self,
        cache: dict[tuple[str, str], int] | None,
        *,
        supermarket_id: int,
        external_id: str | None,
        dedup_key: str,
        product_id: int,
    ) -> None:
        """Store product identity mappings in the per-run cache."""
        if cache is None:
            return
        if external_id:
            cache[("external_id", f"{supermarket_id}:{external_id}")] = product_id
        cache[("dedup_key", f"{supermarket_id}:{dedup_key}")] = product_id

    def _lookup_cached_product_id(
        self,
        cache: dict[tuple[str, str], int] | None,
        *,
        supermarket_id: int,
        external_id: str | None,
        dedup_key: str,
    ) -> int | None:
        """Return a cached product id for an offer identity, when available."""
        if cache is None:
            return None
        if external_id:
            cached = cache.get(("external_id", f"{supermarket_id}:{external_id}"))
            if cached is not None:
                return cached
        return cache.get(("dedup_key", f"{supermarket_id}:{dedup_key}"))

    def _upsert_product(
        self,
        supermarket_id: int,
        category_id: int,
        offer: OfferIn,
        *,
        product_cache: dict[tuple[str, str], int] | None = None,
    ) -> tuple[int, bool]:
        """Insert or update the product and report whether it was created."""
        cached_id = self._lookup_cached_product_id(
            product_cache,
            supermarket_id=supermarket_id,
            external_id=offer.external_id,
            dedup_key=offer.dedup_key,
        )

        product = None
        if cached_id is not None:
            product = self._conn.execute(
                """
                SELECT id, external_id, sku_id, ean, name, description, brand, unit,
                       base_unit, base_quantity, image_url, category_id, dedup_key
                FROM products
                WHERE id = ?
                """,
                (cached_id,),
            ).fetchone()

        if product is None and offer.external_id is not None:
            product = self._conn.execute(
                """
                SELECT id, external_id, sku_id, ean, name, description, brand, unit,
                       base_unit, base_quantity, image_url, category_id, dedup_key
                FROM products
                WHERE supermarket_id = ? AND external_id = ?
                """,
                (supermarket_id, offer.external_id),
            ).fetchone()
        if product is None:
            product = self._conn.execute(
                """
                SELECT id, external_id, sku_id, ean, name, description, brand, unit,
                       base_unit, base_quantity, image_url, category_id, dedup_key
                FROM products
                WHERE supermarket_id = ? AND dedup_key = ?
                """,
                (supermarket_id, offer.dedup_key),
            ).fetchone()

        base_quantity_val = (
            None if offer.base_quantity is None else float(offer.base_quantity)
        )
        if product is None:
            enrichment_status = "matched" if offer.ean else "pending"
            row = self._conn.execute(
                """
                INSERT INTO products (
                    supermarket_id, external_id, sku_id, ean, name, description,
                    brand, unit, base_unit, base_quantity, image_url, category_id,
                    dedup_key, enrichment_status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    supermarket_id,
                    offer.external_id,
                    offer.sku_id,
                    offer.ean,
                    offer.name,
                    offer.description,
                    offer.brand,
                    offer.unit,
                    offer.base_unit,
                    base_quantity_val,
                    offer.image_url,
                    category_id,
                    offer.dedup_key,
                    enrichment_status,
                ),
            ).fetchone()
            product_id = int(row["id"])
            self._remember_product(
                product_cache,
                supermarket_id=supermarket_id,
                external_id=offer.external_id,
                dedup_key=offer.dedup_key,
                product_id=product_id,
            )
            return product_id, True

        product_id = int(product["id"])
        external_id = offer.external_id or product["external_id"]
        if product["external_id"] and offer.external_id not in (None, product["external_id"]):
            # Keep the existing identifier to avoid colliding with another SKU.
            external_id = product["external_id"]

        resolved_ean = offer.ean or product["ean"]
        resolved_image_url = offer.image_url or product["image_url"]
        resolved_brand = offer.brand or product["brand"]
        resolved_base_unit = offer.base_unit or product["base_unit"]
        resolved_base_quantity = (
            base_quantity_val if base_quantity_val is not None else product["base_quantity"]
        )
        resolved_category_id = category_id
        if (
            offer.category_slug in PLACEHOLDER_CATEGORY_SLUGS
            and product["category_id"] is not None
        ):
            # A generic bucket must never erase a category resolved elsewhere.
            resolved_category_id = product["category_id"]

        desired = (
            external_id,
            offer.sku_id,
            resolved_ean,
            offer.name,
            offer.description,
            resolved_brand,
            offer.unit,
            resolved_base_unit,
            resolved_base_quantity,
            resolved_image_url,
            resolved_category_id,
        )
        current = (
            product["external_id"],
            product["sku_id"],
            product["ean"],
            product["name"],
            product["description"],
            product["brand"],
            product["unit"],
            product["base_unit"],
            product["base_quantity"],
            product["image_url"],
            product["category_id"],
        )
        if desired != current:
            self._conn.execute(
                """
                UPDATE products
                SET external_id = ?,
                    sku_id = ?,
                    ean = ?,
                    name = ?,
                    description = ?,
                    brand = ?,
                    unit = ?,
                    base_unit = ?,
                    base_quantity = ?,
                    image_url = ?,
                    category_id = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                WHERE id = ?
                """,
                (*desired, product_id),
            )

        self._remember_product(
            product_cache,
            supermarket_id=supermarket_id,
            external_id=external_id,
            dedup_key=offer.dedup_key,
            product_id=product_id,
        )
        return product_id, False

    def _upsert_offer_row(
        self,
        product_id: int,
        store_id: int | None,
        product_created: bool,
        offer: OfferIn,
    ) -> OfferUpsertResult:
        """Insert, refresh, or replace the active offer for a product, store, and campaign."""
        active = self._conn.execute(
            """
            SELECT id, content_hash
            FROM offers
            WHERE product_id = ?
              AND store_id IS ?
              AND channel = ?
              AND campaign_key IS ?
              AND is_active = 1
            ORDER BY id DESC
            LIMIT 1
            """,
            (product_id, store_id, offer.channel, offer.campaign_key),
        ).fetchone()

        if active is not None and active["content_hash"] == offer.content_hash:
            self._conn.execute(
                """
                UPDATE offers
                SET collected_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                    store_scope = ?,
                    confidence = ?,
                    needs_review = ?,
                    review_reason = ?
                WHERE id = ?
                """,
                (
                    offer.store_scope,
                    offer.confidence,
                    1 if offer.needs_review else 0,
                    offer.review_reason,
                    active["id"],
                ),
            )
            return OfferUpsertResult(
                product_id=product_id,
                offer_id=int(active["id"]),
                product_created=product_created,
                offer_created=False,
                price_recorded=False,
            )

        if active is not None:
            self._conn.execute(
                """
                UPDATE offers
                SET is_active = 0
                WHERE product_id = ?
                  AND store_id IS ?
                  AND channel = ?
                  AND campaign_key IS ?
                  AND is_active = 1
                """,
                (product_id, store_id, offer.channel, offer.campaign_key),
            )

        row = self._conn.execute(
            """
            INSERT INTO offers (
                product_id, store_id, channel, campaign_key, store_scope,
                current_price, previous_price, club_price, club_type,
                requires_membership, min_quantity, combo_unit_price,
                limit_per_customer, discount_pct,
                valid_from, valid_until, campaign_tags, confidence,
                needs_review, review_reason, is_active, source_url, content_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            RETURNING id
            """,
            (
                product_id,
                store_id,
                offer.channel,
                offer.campaign_key,
                offer.store_scope,
                float(offer.current_price),
                None if offer.previous_price is None else float(offer.previous_price),
                None if offer.club_price is None else float(offer.club_price),
                offer.club_type,
                1 if offer.requires_membership else 0,
                max(1, offer.min_quantity),
                None if offer.combo_unit_price is None else float(offer.combo_unit_price),
                offer.limit_per_customer,
                None if offer.discount_pct is None else float(offer.discount_pct),
                _isoformat(offer.valid_from),
                _isoformat(offer.valid_until),
                json.dumps(offer.campaign_tags, ensure_ascii=False),
                offer.confidence,
                1 if offer.needs_review else 0,
                offer.review_reason,
                offer.source_url,
                offer.content_hash,
            ),
        ).fetchone()

        self._conn.execute(
            """
            INSERT INTO price_history (
                product_id, store_id, channel, current_price, previous_price,
                club_price, requires_membership
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                product_id,
                store_id,
                offer.channel,
                float(offer.current_price),
                None if offer.previous_price is None else float(offer.previous_price),
                None if offer.club_price is None else float(offer.club_price),
                1 if offer.requires_membership else 0,
            ),
        )

        return OfferUpsertResult(
            product_id=product_id,
            offer_id=int(row["id"]),
            product_created=product_created,
            offer_created=True,
            price_recorded=True,
        )

    def _product_filters(
        self,
        *,
        q: str | None,
        category: str | None,
        supermarket: str | None,
        channel: OfferChannel | None,
        min_price: Decimal | float | None,
        max_price: Decimal | float | None,
        only_discounted: bool,
    ) -> tuple[str, list[object]]:
        """Build the WHERE clause and parameters for product queries."""
        clauses: list[str] = []
        params: list[object] = []

        pattern = _like_pattern(q)
        if pattern is not None:
            clauses.append("(p.name LIKE ? COLLATE NOCASE OR p.brand LIKE ? COLLATE NOCASE)")
            params.extend((pattern, pattern))
        if category:
            clauses.append("c.slug = ?")
            params.append(category)
        if supermarket:
            clauses.append("s.slug = ?")
            params.append(supermarket)
        if channel:
            clauses.append("o.channel = ?")
            params.append(channel)
        if min_price is not None:
            clauses.append("o.current_price >= ?")
            params.append(float(min_price))
        if max_price is not None:
            clauses.append("o.current_price <= ?")
            params.append(float(max_price))
        if only_discounted:
            clauses.append("o.discount_pct IS NOT NULL AND o.discount_pct > 0")

        where = "" if not clauses else "WHERE " + " AND ".join(clauses)
        return where, params


class OfferRepository:
    """Query offers with dynamic filters, sorting, and pagination."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Store the SQLite connection used by every operation."""
        self._conn = conn

    def list_offers(
        self,
        *,
        q: str | None = None,
        category: str | None = None,
        supermarket: str | None = None,
        channel: OfferChannel | None = None,
        min_price: Decimal | float | None = None,
        max_price: Decimal | float | None = None,
        active: bool = True,
        sort: OfferSort = "discount_desc",
        limit: int = _DEFAULT_LIMIT,
        offset: int = 0,
    ) -> PaginatedResponse[OfferOut]:
        """Return offers matching the filters, sorted by discount or price."""
        clauses = ["o.is_active = ?"]
        params: list[object] = [1 if active else 0]

        pattern = _like_pattern(q)
        if pattern is not None:
            clauses.append("(p.name LIKE ? COLLATE NOCASE OR p.brand LIKE ? COLLATE NOCASE)")
            params.extend((pattern, pattern))
        if category:
            clauses.append("c.slug = ?")
            params.append(category)
        if supermarket:
            clauses.append("s.slug = ?")
            params.append(supermarket)
        if channel:
            clauses.append("o.channel = ?")
            params.append(channel)
        if min_price is not None:
            clauses.append("o.current_price >= ?")
            params.append(float(min_price))
        if max_price is not None:
            clauses.append("o.current_price <= ?")
            params.append(float(max_price))

        order = self._order_by(sort)
        where = "WHERE " + " AND ".join(clauses)
        page_limit = _limit(limit)
        page_offset = _offset(offset)

        rows, total = _page(
            self._conn,
            f"{_OFFER_SELECT} {_OFFER_BASE_FROM}",
            _OFFER_BASE_FROM,
            where,
            params,
            order,
            page_limit,
            page_offset,
        )
        return PaginatedResponse[OfferOut](
            items=[_offer_from_row(row) for row in rows],
            total=total,
            limit=page_limit,
            offset=page_offset,
        )

    def _order_by(self, sort: OfferSort) -> str:
        """Return the SQL ordering clause for a supported sort key."""
        if sort == "price_asc":
            return "ORDER BY o.current_price ASC, o.id ASC"
        if sort == "discount_desc":
            return (
                "ORDER BY (o.discount_pct IS NULL) ASC, "
                "o.discount_pct DESC, o.current_price ASC, o.id ASC"
            )
        raise ValueError(f"Unsupported offer sort: {sort!r}")


class ScrapeRunRepository:
    """Record collector executions and their ingestion metrics."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Store the SQLite connection used by every operation."""
        self._conn = conn

    def start(self, supermarket_id: int, store_id: int | None = None) -> int:
        """Insert a running scrape run and return its id."""
        row = self._conn.execute(
            """
            INSERT INTO scrape_runs (supermarket_id, store_id, started_at, status)
            VALUES (?, ?, ?, 'running')
            RETURNING id
            """,
            (supermarket_id, store_id, _now_iso()),
        ).fetchone()
        return int(row["id"])

    def finish(
        self,
        run_id: int,
        *,
        status: ScrapeRunStatus,
        items_found: int = 0,
        items_new: int = 0,
        items_updated: int = 0,
        error: str | None = None,
    ) -> None:
        """Close a scrape run with its final status and item counters."""
        if status not in _SCRAPE_RUN_STATUSES:
            raise ValueError(f"Unsupported scrape run status: {status!r}")

        self._conn.execute(
            """
            UPDATE scrape_runs
            SET finished_at = ?,
                status = ?,
                items_found = ?,
                items_new = ?,
                items_updated = ?,
                error = ?
            WHERE id = ?
            """,
            (_now_iso(), status, items_found, items_new, items_updated, error, run_id),
        )

    def get(self, run_id: int) -> ScrapeRunRecord | None:
        """Return one scrape run by id, or None when it does not exist."""
        row = self._conn.execute(
            f"""
            {_SCRAPE_RUN_SELECT}
            FROM scrape_runs r
            JOIN supermarkets s ON s.id = r.supermarket_id
            WHERE r.id = ?
            """,
            (run_id,),
        ).fetchone()
        return None if row is None else _scrape_run_from_row(row)

    def list_recent(self, limit: int = 10) -> list[ScrapeRunRecord]:
        """Return the most recently started scrape runs."""
        rows = self._conn.execute(
            f"""
            {_SCRAPE_RUN_SELECT}
            FROM scrape_runs r
            JOIN supermarkets s ON s.id = r.supermarket_id
            ORDER BY r.started_at DESC, r.id DESC
            LIMIT ?
            """,
            (_limit(limit),),
        ).fetchall()
        return [_scrape_run_from_row(row) for row in rows]


def _scrape_run_from_row(row: sqlite3.Row) -> ScrapeRunRecord:
    """Convert a joined scrape run row into a `ScrapeRunRecord`."""
    return ScrapeRunRecord(
        id=row["id"],
        supermarket_slug=row["supermarket_slug"],
        store_id=row["store_id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        status=row["status"],
        items_found=row["items_found"],
        items_new=row["items_new"],
        items_updated=row["items_updated"],
        error=row["error"],
    )


class ScrapeExtractionRepository:
    """Persist and query raw extraction payloads and flyer band caches."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        """Store the SQLite connection used by every operation."""
        self._conn = conn

    def insert(self, extraction: RawExtraction) -> int:
        """Insert a raw extraction record and return its id."""
        if extraction.scrape_run_id is None or extraction.supermarket_id is None:
            raise PersistenceError("scrape_run_id and supermarket_id are required")

        row = self._conn.execute(
            """
            INSERT INTO scrape_extractions (
                scrape_run_id, supermarket_id, store_id, channel, campaign_key,
                extraction_type, source_url, file_path, file_size_bytes,
                page_number, band_index, http_status, payload_sha256,
                model_name, prompt_version, parser_version, status, error,
                html_valid_until, pdf_valid_from, pdf_valid_until, raw_payload
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                extraction.scrape_run_id,
                extraction.supermarket_id,
                extraction.store_id,
                extraction.channel,
                extraction.campaign_key,
                extraction.extraction_type,
                extraction.source_url,
                extraction.file_path,
                extraction.file_size_bytes,
                extraction.page_number,
                extraction.band_index,
                extraction.http_status,
                extraction.payload_sha256,
                extraction.model_name,
                extraction.prompt_version,
                extraction.parser_version,
                extraction.status,
                extraction.error,
                extraction.html_valid_until,
                extraction.pdf_valid_from,
                extraction.pdf_valid_until,
                extraction.raw_payload,
            ),
        ).fetchone()
        return int(row["id"])

    def get(self, extraction_id: int) -> RawExtraction | None:
        """Return one extraction by id, or None when it does not exist."""
        row = self._conn.execute(
            "SELECT * FROM scrape_extractions WHERE id = ?",
            (extraction_id,),
        ).fetchone()
        return None if row is None else _extraction_from_row(row)

    def list_by_run(self, scrape_run_id: int) -> list[RawExtraction]:
        """Return all extractions recorded during a scrape run."""
        rows = self._conn.execute(
            """
            SELECT * FROM scrape_extractions
            WHERE scrape_run_id = ?
            ORDER BY id ASC
            """,
            (scrape_run_id,),
        ).fetchall()
        return [_extraction_from_row(row) for row in rows]

    def get_latest_by_band(
        self,
        *,
        supermarket_id: int,
        extraction_type: str,
        payload_sha256: str,
        model_name: str | None,
        prompt_version: str | None,
        parser_version: str | None,
    ) -> dict[tuple[int, int], RawExtraction]:
        """Return the latest extraction per `(page_number, band_index)` for a cache key."""
        rows = self._conn.execute(
            """
            SELECT * FROM scrape_extractions
            WHERE supermarket_id = ?
              AND extraction_type = ?
              AND payload_sha256 = ?
              AND model_name IS ?
              AND prompt_version IS ?
              AND parser_version IS ?
              AND page_number IS NOT NULL
              AND band_index IS NOT NULL
            ORDER BY id DESC
            """,
            (
                supermarket_id,
                extraction_type,
                payload_sha256,
                model_name,
                prompt_version,
                parser_version,
            ),
        ).fetchall()
        latest: dict[tuple[int, int], RawExtraction] = {}
        for row in rows:
            key = (int(row["page_number"]), int(row["band_index"]))
            if key not in latest:
                latest[key] = _extraction_from_row(row)
        return latest


def _extraction_from_row(row: sqlite3.Row) -> RawExtraction:
    """Convert a `scrape_extractions` row into a `RawExtraction` model."""
    return RawExtraction.model_validate(dict(row))
