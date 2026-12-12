"""Read-only endpoints for normalized categories."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CategoryRepositoryDep, PaginationDep
from app.domain.schemas import CategoryWithCountOut, PaginatedResponse

router = APIRouter(tags=["categories"])


@router.get("/categories", response_model=PaginatedResponse[CategoryWithCountOut])
def list_categories(
    repository: CategoryRepositoryDep,
    page: PaginationDep,
    only_comparable: Annotated[
        bool,
        Query(
            description=(
                "Return only categories with at least one EAN shared by two or more supermarkets."
            )
        ),
    ] = False,
) -> PaginatedResponse[CategoryWithCountOut]:
    """List categories with the number of linked active offers."""
    categories = repository.list_with_offer_counts(only_comparable=only_comparable)
    return PaginatedResponse[CategoryWithCountOut](
        items=categories[page.offset : page.offset + page.limit],
        total=len(categories),
        limit=page.limit,
        offset=page.offset,
    )
