"""Shared fixtures for integration tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.persistence.database import get_connection, init_db


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Provide an isolated SQLite file for a test."""
    return tmp_path / "offers.db"


@pytest.fixture
def app(db_path: Path) -> Iterator[FastAPI]:
    """Build an API app backed by an initialized temporary database."""
    with get_connection(db_path) as conn:
        init_db(conn)
    yield create_app(db_path)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """Provide an HTTP test client bound to the API app."""
    with TestClient(app) as test_client:
        yield test_client
