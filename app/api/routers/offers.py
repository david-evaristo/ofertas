"""Read-only endpoints for active and historical offers."""

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.api.deps import OfferRepositoryDep, PaginationDep
from app.domain.schemas import OfferChannel, OfferOut, PaginatedResponse

router = APIRouter(tags=["offers"])


@router.get("/offers", response_model=PaginatedResponse[OfferOut])
def list_offers(
    repository: OfferRepositoryDep,
    page: PaginationDep,
    q: Annotated[str | None, Query(description="Match product name or brand.")] = None,
    category: Annotated[str | None, Query(description="Category slug.")] = None,
    supermarket: Annotated[str | None, Query(description="Supermarket slug.")] = None,
    channel: Annotated[
        OfferChannel | None, Query(description="Offer channel: online or physical.")
    ] = None,
    min_price: Annotated[Decimal | None, Query(ge=0, description="Minimum price.")] = None,
    max_price: Annotated[Decimal | None, Query(ge=0, description="Maximum price.")] = None,
    active: Annotated[bool, Query(description="Filter by active state.")] = True,
    sort: Annotated[
        Literal["discount_desc", "price_asc"],
        Query(description="Ordering: highest discount or lowest price."),
    ] = "discount_desc",
) -> PaginatedResponse[OfferOut]:
    """List offers with filters, sorting, and pagination."""
    return repository.list_offers(
        q=q,
        category=category,
        supermarket=supermarket,
        channel=channel,
        min_price=min_price,
        max_price=max_price,
        active=active,
        sort=sort,
        limit=page.limit,
        offset=page.offset,
    )
