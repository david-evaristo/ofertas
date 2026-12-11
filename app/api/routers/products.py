"""Read-only endpoints for products and their price history."""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import PaginationDep, ProductRepositoryDep
from app.domain.schemas import (
    PaginatedResponse,
    ProductDetailOut,
    ProductOut,
)

router = APIRouter(tags=["products"])


@router.get("/products", response_model=PaginatedResponse[ProductOut])
def list_products(
    repository: ProductRepositoryDep,
    page: PaginationDep,
    q: Annotated[str | None, Query(description="Match product name or brand.")] = None,
    category: Annotated[str | None, Query(description="Category slug.")] = None,
    supermarket: Annotated[str | None, Query(description="Supermarket slug.")] = None,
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
        min_price=min_price,
        max_price=max_price,
        only_discounted=only_discounted,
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
