"""Pydantic contracts for raw offers, persisted offers, and API responses."""

from datetime import datetime
from decimal import Decimal
from typing import Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

T = TypeVar("T")


class RawOffer(BaseModel):
    """Intermediate offer representation extracted by the collector before normalization."""

    supermarket_slug: str
    store_region_key: str | None = None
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
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    campaign_tags: list[str] = Field(default_factory=list)
    source_url: str


class OfferIn(BaseModel):
    """Validated, normalized offer data ready for persistence."""

    supermarket_slug: str = Field(min_length=1)
    store_region_key: str | None = None
    external_id: str | None = None
    sku_id: str | None = None
    ean: str | None = None
    name: str = Field(min_length=1)
    description: str | None = None
    brand: str | None = None
    unit: str = "un"
    image_url: str | None = None
    category_name: str = "Sem Categoria"
    category_slug: str = "sem-categoria"
    dedup_key: str = Field(min_length=8)
    current_price: Decimal = Field(gt=Decimal("0"))
    previous_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    discount_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    campaign_tags: list[str] = Field(default_factory=list)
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
    current_price: Decimal
    previous_price: Decimal | None = None
    collected_at: datetime


class OfferSummaryOut(BaseModel):
    """Compact active-offer summary embedded in product responses."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    store_id: int | None = None
    current_price: Decimal
    previous_price: Decimal | None = None
    discount_pct: Decimal | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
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
    current_price: Decimal
    previous_price: Decimal | None = None
    discount_pct: Decimal | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    is_active: bool
    source_url: str
    collected_at: datetime


class ProductDetailOut(ProductOut):
    """Product details with its recent price history."""

    price_history: list[PriceHistoryOut] = Field(default_factory=list)


ComparisonMatchType = Literal["ean"]


class ComparisonOfferOut(BaseModel):
    """Best active offer for a product at a single supermarket."""

    model_config = ConfigDict(from_attributes=True)

    supermarket_id: int
    supermarket_slug: str
    supermarket_name: str
    product_id: int
    product_name: str
    store_id: int | None = None
    current_price: Decimal
    previous_price: Decimal | None = None
    discount_pct: Decimal | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    source_url: str
    collected_at: datetime


class ProductComparisonOut(BaseModel):
    """Cross-supermarket price comparison group for a matched product."""

    ean: str | None = None
    match_type: ComparisonMatchType = "ean"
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
