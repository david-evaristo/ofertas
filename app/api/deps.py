"""Dependency helpers for database access, repositories, and pagination."""

import sqlite3
from collections.abc import Generator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query, Request

from app.persistence.database import get_connection
from app.persistence.repositories import (
    CategoryRepository,
    OfferRepository,
    ProductRepository,
    StoreRepository,
    SupermarketRepository,
)


def get_db(request: Request) -> Generator[sqlite3.Connection]:
    """Open a per-request SQLite connection to the configured database."""
    db_path = request.app.state.database_path
    with get_connection(db_path) as conn:
        yield conn


DbConnection = Annotated[sqlite3.Connection, Depends(get_db)]


def get_supermarket_repository(conn: DbConnection) -> SupermarketRepository:
    """Return a supermarket repository bound to the request connection."""
    return SupermarketRepository(conn)


def get_store_repository(conn: DbConnection) -> StoreRepository:
    """Return a store repository bound to the request connection."""
    return StoreRepository(conn)


def get_category_repository(conn: DbConnection) -> CategoryRepository:
    """Return a category repository bound to the request connection."""
    return CategoryRepository(conn)


def get_product_repository(conn: DbConnection) -> ProductRepository:
    """Return a product repository bound to the request connection."""
    return ProductRepository(conn)


def get_offer_repository(conn: DbConnection) -> OfferRepository:
    """Return an offer repository bound to the request connection."""
    return OfferRepository(conn)


SupermarketRepositoryDep = Annotated[
    SupermarketRepository, Depends(get_supermarket_repository)
]
StoreRepositoryDep = Annotated[StoreRepository, Depends(get_store_repository)]
CategoryRepositoryDep = Annotated[CategoryRepository, Depends(get_category_repository)]
ProductRepositoryDep = Annotated[ProductRepository, Depends(get_product_repository)]
OfferRepositoryDep = Annotated[OfferRepository, Depends(get_offer_repository)]


@dataclass(frozen=True)
class Pagination:
    """Validated page size and offset shared by listing endpoints."""

    limit: int
    offset: int


def pagination(
    limit: Annotated[int, Query(ge=1, le=100, description="Maximum items per page.")] = 20,
    offset: Annotated[int, Query(ge=0, description="Number of items to skip.")] = 0,
) -> Pagination:
    """Return the validated pagination parameters."""
    return Pagination(limit=limit, offset=offset)


PaginationDep = Annotated[Pagination, Depends(pagination)]
