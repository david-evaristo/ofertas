"""Read-only endpoints for products and their price history."""

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import PaginationDep, ProductRepositoryDep
from app.domain.schemas import (
    OfferChannel,
    PaginatedResponse,
    PriceMode,
    ProductComparisonOut,
    ProductDetailOut,
    ProductOut,
)
from app.persistence.repositories import MatchLevelFilter

router = APIRouter(tags=["products"])


@router.get("/products", response_model=PaginatedResponse[ProductOut])
def list_products(
    repository: ProductRepositoryDep,
    page: PaginationDep,
    q: Annotated[str | None, Query(description="Match product name or brand.")] = None,
    category: Annotated[str | None, Query(description="Category slug.")] = None,
    supermarket: Annotated[str | None, Query(description="Supermarket slug.")] = None,
    channel: Annotated[
        OfferChannel | None, Query(description="Offer channel: online or physical.")
    ] = None,
    min_price: Annotated[Decimal | None, Query(ge=0, description="Minimum price.")] = None,
    max_price: Annotated[Decimal | None, Query(ge=0, description="Maximum price.")] = None,
    only_discounted: Annotated[
        bool, Query(description="Return only products with a discount.")
    ] = False,
) -> PaginatedResponse[ProductOut]:
    """List products that have an active offer, with dynamic filters."""
    return repository.list_products(
        q=q,
        category=category,
        supermarket=supermarket,
        channel=channel,
        min_price=min_price,
        max_price=max_price,
        only_discounted=only_discounted,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/products/compare", response_model=PaginatedResponse[ProductComparisonOut])
def compare_products(
    repository: ProductRepositoryDep,
    page: PaginationDep,
    q: Annotated[str | None, Query(description="Match product name, brand, or EAN.")] = None,
    category: Annotated[str | None, Query(description="Category slug.")] = None,
    supermarket: Annotated[
        list[str] | None,
        Query(description="Restrict comparison to specific supermarket slugs."),
    ] = None,
    min_supermarkets: Annotated[
        int, Query(ge=1, description="Minimum number of distinct supermarkets.")
    ] = 2,
    match_level: Annotated[
        MatchLevelFilter,
        Query(description="Comparison match level: exact, same_brand, equivalent, or all."),
    ] = "all",
    price_mode: Annotated[
        PriceMode,
        Query(description="Pricing mode: best (includes club prices) or regular (non-club only)."),
    ] = "best",
    channel: Annotated[
        OfferChannel | None,
        Query(description="Optional offer channel filter: online or physical."),
    ] = None,
    sort: Annotated[
        Literal["savings_pct_desc", "savings_desc", "min_price_asc"],
        Query(
            description=(
                "Ordering: highest percentage savings, absolute savings, or lowest price."
            )
        ),
    ] = "savings_pct_desc",
) -> PaginatedResponse[ProductComparisonOut]:
    """Compare active prices for matched products across supermarkets."""
    return repository.list_product_comparisons(
        q=q,
        category=category,
        supermarkets=supermarket,
        min_supermarkets=min_supermarkets,
        match_level=match_level,
        price_mode=price_mode,
        channel=channel,
        sort=sort,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/products/{product_id}", response_model=ProductDetailOut)
def get_product(
    product_id: int,
    repository: ProductRepositoryDep,
) -> ProductDetailOut:
    """Return a product with its active offer and recent price history."""
    product = repository.get_product(product_id)
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product not found: {product_id}",
        )

    history = repository.list_price_history(product_id)
    return ProductDetailOut(
        **product.model_dump(),
        price_history=history,
    )


@router.get("/products/{product_id}/compare", response_model=ProductComparisonOut)
def compare_product(
    product_id: int,
    repository: ProductRepositoryDep,
    match_level: Annotated[
        MatchLevelFilter,
        Query(description="Comparison match level: exact, same_brand, equivalent, or all."),
    ] = "all",
    price_mode: Annotated[
        PriceMode,
        Query(description="Pricing mode: best (includes club prices) or regular (non-club only)."),
    ] = "best",
    channel: Annotated[
        OfferChannel | None,
        Query(description="Optional offer channel filter: online or physical."),
    ] = None,
) -> ProductComparisonOut:
    """Compare one product's active price against equivalents in other supermarkets."""
    comparison = repository.compare_product(
        product_id,
        match_level=match_level,
        price_mode=price_mode,
        channel=channel,
    )
    if comparison is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product not found or has no active offer: {product_id}",
        )
    return comparison
