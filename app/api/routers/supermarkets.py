"""Read-only endpoints for supermarkets and their stores."""

from fastapi import APIRouter, HTTPException, status

from app.api.deps import PaginationDep, StoreRepositoryDep, SupermarketRepositoryDep
from app.domain.schemas import PaginatedResponse, StoreOut, SupermarketOut

router = APIRouter(tags=["supermarkets"])


@router.get("/supermarkets", response_model=PaginatedResponse[SupermarketOut])
def list_supermarkets(
    repository: SupermarketRepositoryDep,
    page: PaginationDep,
) -> PaginatedResponse[SupermarketOut]:
    """List registered supermarkets ordered by name."""
    supermarkets = repository.list_all()
    return PaginatedResponse[SupermarketOut](
        items=supermarkets[page.offset : page.offset + page.limit],
        total=len(supermarkets),
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/supermarkets/{slug}/stores",
    response_model=PaginatedResponse[StoreOut],
)
def list_supermarket_stores(
    slug: str,
    supermarkets: SupermarketRepositoryDep,
    stores: StoreRepositoryDep,
    page: PaginationDep,
) -> PaginatedResponse[StoreOut]:
    """List the monitored stores (regions/CEPs) of a supermarket."""
    supermarket = supermarkets.get_by_slug(slug)
    if supermarket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Supermarket not found: {slug}",
        )

    supermarket_stores = stores.list_by_supermarket(supermarket.id)
    return PaginatedResponse[StoreOut](
        items=supermarket_stores[page.offset : page.offset + page.limit],
        total=len(supermarket_stores),
        limit=page.limit,
        offset=page.offset,
    )
