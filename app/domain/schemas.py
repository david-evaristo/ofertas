"""Pydantic contracts for raw offers, persisted offers, and API responses."""

from datetime import datetime
from decimal import Decimal
from typing import Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)

T = TypeVar("T")

OfferChannel = Literal["online", "physical"]
StoreScope = Literal["all", "specific", "unknown"]
ExtractionStatus = Literal["pending", "success", "failed"]
BaseUnit = Literal["kg", "l", "un"]


class RawOffer(BaseModel):
    """Intermediate offer representation extracted by the collector before normalization."""

    supermarket_slug: str
    store_region_key: str | None = None
    store_region_keys: list[str] = Field(default_factory=list)
    channel: OfferChannel = "online"
    campaign_key: str | None = None
    store_scope: StoreScope = "specific"
    external_id: str | None = None
    sku_id: str | None = None
    ean: str | None = None
    name: str
    description: str | None = None
    brand: str | None = None
    unit: str | None = None
    image_url: str | None = None
    category_path: list[str] = Field(default_factory=list)
    raw_current_price: str | float | int | Decimal
    raw_previous_price: str | float | int | Decimal | None = None
    raw_club_price: str | float | int | Decimal | None = None
    club_type: str | None = None
    requires_membership: bool = False
    min_quantity: int = Field(default=1, ge=1)
    raw_combo_unit_price: str | float | int | Decimal | None = None
    limit_per_customer: str | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    campaign_tags: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    needs_review: bool = False
    review_reason: str | None = None
    source_url: str


class OfferIn(BaseModel):
    """Validated, normalized offer data ready for persistence."""

    supermarket_slug: str = Field(min_length=1)
    store_region_key: str | None = None
    store_region_keys: list[str] = Field(default_factory=list)
    channel: OfferChannel = "online"
    campaign_key: str | None = None
    store_scope: StoreScope = "specific"
    external_id: str | None = None
    sku_id: str | None = None
    ean: str | None = None
    name: str = Field(min_length=1)
    description: str | None = None
    brand: str | None = None
    unit: str = "un"
    base_unit: BaseUnit | None = None
    base_quantity: Decimal | None = Field(default=None, gt=Decimal("0"))
    image_url: str | None = None
    category_name: str = "Sem Categoria"
    category_slug: str = "sem-categoria"
    dedup_key: str = Field(min_length=8)
    current_price: Decimal = Field(gt=Decimal("0"))
    previous_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    club_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    club_type: str | None = None
    requires_membership: bool = False
    min_quantity: int = Field(default=1, ge=1)
    combo_unit_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    limit_per_customer: str | None = None
    discount_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    campaign_tags: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    needs_review: bool = False
    review_reason: str | None = None
    source_url: str = Field(min_length=1)
    content_hash: str = Field(min_length=8)

    @field_validator("previous_price")
    @classmethod
    def validate_previous_price(cls, value: Decimal | None, info: ValidationInfo) -> Decimal | None:
        """Discard a previous price that is not higher than the current price."""
        current = info.data.get("current_price")
        if value is not None and current is not None and value < current:
            return None
        return value

    @field_validator("club_price")
    @classmethod
    def validate_club_price(cls, value: Decimal | None, info: ValidationInfo) -> Decimal | None:
        """Discard a club price that is not strictly lower than the current price."""
        current = info.data.get("current_price")
        if value is not None and current is not None and value >= current:
            return None
        return value


class SupermarketOut(BaseModel):
    """Supermarket row returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name: str
    website: str
    city: str


class StoreOut(BaseModel):
    """Store row returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    supermarket_id: int
    name: str
    city: str
    region_key: str


class CategoryOut(BaseModel):
    """Category row returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str


class CategoryWithCountOut(CategoryOut):
    """Category row with the number of linked active offers."""

    offer_count: int


class PriceHistoryOut(BaseModel):
    """Point in the price history of a product at a store."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    store_id: int | None = None
    channel: OfferChannel = "online"
    current_price: Decimal
    previous_price: Decimal | None = None
    club_price: Decimal | None = None
    requires_membership: bool = False
    collected_at: datetime


class OfferSummaryOut(BaseModel):
    """Compact active-offer summary embedded in product responses."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    store_id: int | None = None
    channel: OfferChannel = "online"
    campaign_key: str | None = None
    store_scope: StoreScope = "specific"
    current_price: Decimal
    previous_price: Decimal | None = None
    club_price: Decimal | None = None
    club_type: str | None = None
    requires_membership: bool = False
    min_quantity: int = 1
    combo_unit_price: Decimal | None = None
    limit_per_customer: str | None = None
    discount_pct: Decimal | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    confidence: float | None = None
    needs_review: bool = False
    review_reason: str | None = None
    is_active: bool
    source_url: str
    collected_at: datetime


class ProductOut(BaseModel):
    """Product row with its category and active offer, returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    supermarket_id: int
    supermarket_slug: str
    supermarket_name: str
    external_id: str | None = None
    sku_id: str | None = None
    ean: str | None = None
    name: str
    description: str | None = None
    brand: str | None = None
    unit: str
    image_url: str | None = None
    category: CategoryOut | None = None
    active_offer: OfferSummaryOut | None = None
    updated_at: datetime


class OfferOut(BaseModel):
    """Full offer row returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    product_name: str
    brand: str | None = None
    unit: str
    image_url: str | None = None
    category_name: str | None = None
    category_slug: str | None = None
    supermarket_slug: str
    supermarket_name: str
    store_id: int | None = None
    channel: OfferChannel = "online"
    campaign_key: str | None = None
    store_scope: StoreScope = "specific"
    current_price: Decimal
    previous_price: Decimal | None = None
    club_price: Decimal | None = None
    club_type: str | None = None
    requires_membership: bool = False
    min_quantity: int = 1
    combo_unit_price: Decimal | None = None
    limit_per_customer: str | None = None
    discount_pct: Decimal | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    confidence: float | None = None
    needs_review: bool = False
    review_reason: str | None = None
    is_active: bool
    source_url: str
    collected_at: datetime


class ProductDetailOut(ProductOut):
    """Product details with its recent price history."""

    price_history: list[PriceHistoryOut] = Field(default_factory=list)


ComparisonMatchType = Literal["ean", "canonical"]
ComparisonMatchLevel = Literal["exact", "same_brand", "equivalent"]
PriceMode = Literal["best", "regular"]


class ComparisonOfferOut(BaseModel):
    """Best active offer for a product at a single supermarket."""

    model_config = ConfigDict(from_attributes=True)

    supermarket_id: int
    supermarket_slug: str
    supermarket_name: str
    product_id: int
    product_name: str
    brand: str | None = None
    unit: str = "un"
    store_id: int | None = None
    channel: OfferChannel = "online"
    campaign_key: str | None = None
    store_scope: StoreScope = "specific"
    current_price: Decimal
    previous_price: Decimal | None = None
    club_price: Decimal | None = None
    club_type: str | None = None
    requires_membership: bool = False
    effective_price: Decimal | None = None
    price_is_club: bool = False
    base_unit: BaseUnit | None = None
    base_quantity: Decimal | None = None
    unit_price: Decimal | None = None
    limit_per_customer: str | None = None
    discount_pct: Decimal | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    confidence: float | None = None
    needs_review: bool = False
    review_reason: str | None = None
    source_url: str
    collected_at: datetime


class ProductComparisonOut(BaseModel):
    """Cross-supermarket price comparison group for a matched product."""

    ean: str | None = None
    match_type: ComparisonMatchType = "ean"
    match_level: ComparisonMatchLevel = "exact"
    match_score: float = 1.0
    price_mode: PriceMode = "best"
    comparison_unit: BaseUnit | None = None
    name: str
    brand: str | None = None
    unit: str
    image_url: str | None = None
    category: CategoryOut | None = None
    supermarket_count: int
    min_price: Decimal
    max_price: Decimal
    savings_amount: Decimal
    savings_pct: Decimal
    best_supermarket_slug: str
    offers: list[ComparisonOfferOut]


class HealthOut(BaseModel):
    """Health check response with database connectivity status."""

    status: str
    database: str


class PaginatedResponse[T](BaseModel):
    """Generic paginated response envelope."""

    items: list[T]
    total: int
    limit: int
    offset: int


class RawExtraction(BaseModel):
    """Raw extraction record persisted in `scrape_extractions`."""

    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    scrape_run_id: int | None = None
    supermarket_id: int | None = None
    store_id: int | None = None
    channel: OfferChannel = "online"
    campaign_key: str | None = None
    extraction_type: str
    source_url: str
    file_path: str | None = None
    file_size_bytes: int | None = None
    page_number: int | None = None
    band_index: int | None = None
    http_status: int | None = None
    payload_sha256: str
    model_name: str | None = None
    prompt_version: str | None = None
    parser_version: str | None = None
    status: ExtractionStatus = "success"
    error: str | None = None
    html_valid_until: str | None = None
    pdf_valid_from: str | None = None
    pdf_valid_until: str | None = None
    raw_payload: str
    extracted_at: str | None = None


class FlyerItemExtraction(BaseModel):
    """Single product offer extracted from a flyer image band."""

    name: str = Field(min_length=1)
    brand: str | None = None
    unit: str | None = None
    category: str | None = None
    regular_price: float | None = None
    previous_price: float | None = None
    club_price: float | None = None
    club_type: str | None = None
    requires_membership: bool = False
    limit_per_customer: str | None = None
    min_quantity: int | None = None
    combo_unit_price: float | None = None
    combo_description: str | None = None
    item_valid_until: str | None = None
    only_stores: list[str] = Field(default_factory=list)
    exclude_stores: list[str] = Field(default_factory=list)
    store_scope: StoreScope = "all"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    notes: str | None = None
    image_bbox: list[int] | None = None
    _bbox_rejected: bool = PrivateAttr(default=False)

    @field_validator("image_bbox", mode="before")
    @classmethod
    def _validate_image_bbox(cls, value: object) -> list[int] | None:
        """Accept only valid 0-1000 bounding boxes covering 2%-90% of the band."""
        if value is None:
            return None
        if not isinstance(value, list | tuple) or len(value) != 4:
            return None
        if any(isinstance(coord, bool) or not isinstance(coord, int) for coord in value):
            return None
        x0, y0, x1, y1 = value
        if not (0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000):
            return None
        area = (x1 - x0) * (y1 - y0)
        if area < 20_000 or area > 900_000:
            return None
        return [x0, y0, x1, y1]

    @model_validator(mode="wrap")
    @classmethod
    def _track_rejected_bbox(cls, data: object, handler: object) -> "FlyerItemExtraction":
        """Record when a non-null `image_bbox` was rejected by field validation."""
        raw_bbox = data.get("image_bbox") if isinstance(data, dict) else None
        instance: FlyerItemExtraction = handler(data)  # type: ignore[operator]
        if raw_bbox is not None and instance.image_bbox is None:
            instance._bbox_rejected = True
        return instance


class FlyerBandExtraction(BaseModel):
    """Structured output returned by the vision model for one flyer band."""

    items: list[FlyerItemExtraction] = Field(default_factory=list)
    pdf_valid_from: str | None = None
    pdf_valid_until: str | None = None
    campaign_only_stores: list[str] = Field(default_factory=list)
    is_online_only: bool = False
    section_notes: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
