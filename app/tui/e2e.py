"""End-to-end smoke test of the cross-supermarket comparison flow.

Seeds a temporary SQLite database, starts the API and the Vite dev server on free
ports, drives the SPA with Playwright, and asserts the main comparison journey.
It is invoked from the TUI and never runs as part of the pytest suite.
"""

import os
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from app.domain.schemas import OfferIn
from app.persistence.database import get_connection, init_db
from app.persistence.repositories import (
    ProductRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.normalizer import make_content_hash, make_dedup_key
from app.processing.prices import calculate_discount_pct
from app.tui.runner import PROJECT_ROOT
from app.tui.services import (
    FRONTEND_DIR,
    LOCAL_HOST,
    ManagedProcess,
    api_argv,
    free_port,
    frontend_argv,
    wait_for_url,
)

VALID_UNTIL = datetime(2030, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class E2EResult:
    """Outcome of one E2E smoke run."""

    passed: bool
    cancelled: bool = False
    error: str | None = None


def build_offer(
    *,
    name: str,
    external_id: str,
    ean: str,
    category_name: str,
    category_slug: str,
    current_price: Decimal,
    supermarket_slug: str,
    store_region_key: str,
) -> OfferIn:
    """Build a normalized offer for the E2E seed database."""
    tags = ["E2E"]
    return OfferIn(
        supermarket_slug=supermarket_slug,
        store_region_key=store_region_key,
        external_id=external_id,
        sku_id=f"sku-{external_id}",
        ean=ean,
        name=name,
        brand="E2E Brand",
        unit="un",
        category_name=category_name,
        category_slug=category_slug,
        dedup_key=make_dedup_key(name, "E2E Brand", "un"),
        current_price=current_price,
        previous_price=None,
        discount_pct=calculate_discount_pct(current_price, None),
        valid_until=VALID_UNTIL,
        campaign_tags=tags,
        source_url="https://example.com/e2e",
        content_hash=make_content_hash(current_price, None, None, VALID_UNTIL, tags),
    )


def seed_database(db_path: Path) -> None:
    """Create a deterministic catalog with comparable and unmatched products."""
    with get_connection(db_path) as conn:
        init_db(conn)
        supermarkets = SupermarketRepository(conn)
        stores = StoreRepository(conn)
        products = ProductRepository(conn)

        savegnago_id = supermarkets.upsert(
            slug="savegnago",
            name="Savegnago",
            website="https://www.savegnago.com.br",
            city="Sao Carlos",
        )
        jauserve_id = supermarkets.upsert(
            slug="jauserve",
            name="Jau Serve",
            website="https://www.jauserve.com.br",
            city="Sao Carlos",
        )
        stores.upsert(
            supermarket_id=savegnago_id,
            region_key="13563-150",
            name="Savegnago Sao Carlos",
            city="Sao Carlos",
        )
        stores.upsert(
            supermarket_id=jauserve_id,
            region_key="13560-190",
            name="Jau Serve Sao Carlos",
            city="Sao Carlos",
        )

        for index in range(1, 22):
            ean = f"789000000{index:04d}"
            name = f"Comparable Product {index:02d}"
            for prefix, slug, region, base in (
                ("sav", "savegnago", "13563-150", "10.00"),
                ("jau", "jauserve", "13560-190", "12.00"),
            ):
                products.upsert_offer(
                    build_offer(
                        name=name,
                        external_id=f"{prefix}-{index}",
                        ean=ean,
                        category_name="Grocery",
                        category_slug="grocery",
                        current_price=Decimal(base) + Decimal(index),
                        supermarket_slug=slug,
                        store_region_key=region,
                    )
                )

        products.upsert_offer(
            build_offer(
                name="Unmatched Product",
                external_id="sav-unmatched",
                ean="7899999999999",
                category_name="Unmatched",
                category_slug="unmatched",
                current_price=Decimal("9.99"),
                supermarket_slug="savegnago",
                store_region_key="13563-150",
            )
        )


def run_browser_checks(frontend_url: str) -> None:
    """Drive the comparison page and product detail with a real browser."""
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()

            page.goto(f"{frontend_url}/comparar", wait_until="networkidle")
            expect(page.get_by_role("heading", name="Comparar preços")).to_be_visible()
            expect(page.get_by_text("Comparable Product 01", exact=True)).to_be_visible()

            options = page.locator("select").first.locator("option").all_inner_texts()
            assert any("Grocery" in option for option in options), options
            assert not any("Unmatched" in option for option in options), options

            with page.expect_response(
                lambda r: "/products/compare" in r.url and "supermarket=jauserve" in r.url
            ):
                page.get_by_role("checkbox", name="Jau Serve").click()
            with page.expect_response(
                lambda r: (
                    "/products/compare" in r.url
                    and "supermarket=jauserve" in r.url
                    and "supermarket=savegnago" in r.url
                )
            ):
                page.get_by_role("checkbox", name="Savegnago").click()
            page.wait_for_url(
                lambda url: "supermarket=jauserve" in url and "supermarket=savegnago" in url
            )
            expect(page.get_by_text("Buscando comparações...")).to_be_hidden()
            expect(page.get_by_text("Comparable Product 01", exact=True)).to_be_visible()
            next_button = page.get_by_role("button", name="Próxima")
            expect(next_button).to_be_enabled()
            with page.expect_response(lambda r: "offset=20" in r.url):
                next_button.click()
            page.wait_for_url(lambda url: "offset=20" in url)
            expect(page.get_by_text("Comparable Product 21", exact=True)).to_be_visible()

            page.locator("article h2 a").first.click()
            page.wait_for_url(lambda url: "/produtos/" in url)
            expect(
                page.locator("section[aria-label='Comparação de preços entre supermercados']")
            ).to_be_visible()
            expect(page.get_by_text("2 supermercados", exact=True)).to_be_visible()
            context.close()
        finally:
            browser.close()


def run_smoke(
    on_line: Callable[[str], None],
    cancel: threading.Event,
) -> E2EResult:
    """Run the full E2E smoke test, streaming progress and server logs to `on_line`."""
    if shutil.which("npm") is None:
        return E2EResult(False, error="npm is required to start the frontend dev server")
    if not (FRONTEND_DIR / "node_modules").is_dir():
        return E2EResult(False, error="Run `npm install` in frontend/ first")

    api: ManagedProcess | None = None
    vite: ManagedProcess | None = None
    with tempfile.TemporaryDirectory(prefix="ofertas-e2e-") as temporary:
        db_path = Path(temporary) / "e2e.db"
        try:
            on_line("Seeding temporary database")
            seed_database(db_path)

            api_port, frontend_port = free_port(), free_port()
            api_url = f"http://{LOCAL_HOST}:{api_port}"
            frontend_url = f"http://{LOCAL_HOST}:{frontend_port}"

            api_env = {
                **os.environ,
                "DATABASE_PATH": str(db_path),
                "APP_ENV": "test",
                "API_CORS_ORIGINS": frontend_url,
            }
            vite_env = {**os.environ, "VITE_API_BASE_URL": api_url}

            api = ManagedProcess(
                "e2e-api",
                api_argv(api_port),
                cwd=PROJECT_ROOT,
                env=api_env,
                on_line=lambda line: on_line(f"[api] {line}"),
            )
            vite = ManagedProcess(
                "e2e-front",
                frontend_argv(frontend_port),
                cwd=FRONTEND_DIR,
                env=vite_env,
                on_line=lambda line: on_line(f"[front] {line}"),
            )
            on_line(f"Starting API on {api_url} and frontend on {frontend_url}")
            api.start()
            vite.start()

            def aborted() -> bool:
                """Stop waiting when cancelled or when a server died."""
                return cancel.is_set() or not (api.running and vite.running)

            wait_for_url(f"{api_url}/health", should_abort=aborted)
            wait_for_url(f"{frontend_url}/comparar", should_abort=aborted)
            if cancel.is_set():
                return E2EResult(False, cancelled=True)

            on_line("Running browser checks")
            run_browser_checks(frontend_url)
            return E2EResult(True)
        except Exception as exc:  # noqa: BLE001 - report any failure to the UI
            if cancel.is_set():
                return E2EResult(False, cancelled=True)
            return E2EResult(False, error=f"{type(exc).__name__}: {exc}")
        finally:
            for process in (vite, api):
                if process is not None:
                    process.stop()


def main() -> int:
    """Run the smoke test headlessly (for CI) and return a process exit code."""
    result = run_smoke(print, threading.Event())
    if result.passed:
        print("E2E comparison smoke test passed")
        return 0
    print(f"E2E comparison smoke test failed: {result.error}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
