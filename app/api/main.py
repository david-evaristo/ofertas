"""FastAPI application factory, health check, and global error handling."""

import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.deps import DbConnection
from app.api.routers import categories, offers, products, supermarkets
from app.config import get_settings
from app.domain.exceptions import OffersError
from app.domain.schemas import HealthOut


def create_app(database_path: Path | str | None = None) -> FastAPI:
    """Build the read-only FastAPI application for a given database path."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Read-only API for supermarket promotions in Sao Carlos/SP.",
    )
    app.state.database_path = (
        settings.database_path if database_path is None else Path(database_path)
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.get("/health", response_model=HealthOut, tags=["health"])
    def health(conn: DbConnection) -> HealthOut:
        """Report API status and SQLite connectivity."""
        try:
            conn.execute("SELECT 1").fetchone()
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Database unavailable: {exc}",
            ) from exc
        return HealthOut(status="ok", database="ok")

    @app.exception_handler(OffersError)
    async def offers_error_handler(
        request: Request, exc: OffersError
    ) -> JSONResponse:
        """Translate domain errors into a JSON 500 response."""
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": str(exc)},
        )

    app.include_router(supermarkets.router)
    app.include_router(categories.router)
    app.include_router(products.router)
    app.include_router(offers.router)
    app.mount(
        "/media",
        StaticFiles(directory=settings.flyer_media_dir, check_dir=False),
        name="media",
    )
    return app


app = create_app()
