"""Read-only endpoints for normalized categories."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CategoryRepositoryDep, PaginationDep
from app.domain.schemas import CategoryWithCountOut, OfferChannel, PaginatedResponse, PriceMode
from app.persistence.repositories import MatchLevelFilter

router = APIRouter(tags=["categories"])


@router.get("/categories", response_model=PaginatedResponse[CategoryWithCountOut])
def list_categories(
    repository: CategoryRepositoryDep,
    page: PaginationDep,
    only_comparable: Annotated[
        bool,
        Query(
            description=(
                "Return only categories with at least one comparison group shared by multiple "
                "supermarkets."
            )
        ),
    ] = False,
    supermarket: Annotated[
        list[str] | None,
        Query(
            description=(
                "Restrict comparable categories to specific supermarket slugs."
            )
        ),
    ] = None,
    min_supermarkets: Annotated[
        int,
        Query(
            ge=1,
            description="Minimum number of supermarkets for comparable categories.",
        ),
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
) -> PaginatedResponse[CategoryWithCountOut]:
    """List categories with the number of linked active offers."""
    categories = repository.list_with_offer_counts(
        only_comparable=only_comparable,
        supermarkets=supermarket,
        min_supermarkets=min_supermarkets,
        match_level=match_level,
        price_mode=price_mode,
        channel=channel,
    )
    return PaginatedResponse[CategoryWithCountOut](
        items=categories[page.offset : page.offset + page.limit],
        total=len(categories),
        limit=page.limit,
        offset=page.offset,
    )
