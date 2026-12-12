"""End-to-end smoke test for the cross-supermarket comparison flow.

The script seeds a temporary SQLite database, starts the FastAPI backend and the
Vite development server, drives the SPA with Playwright, and asserts the main
comparison journey. It is intentionally separate from the pytest suite so the
default tests remain fast and network-free.
"""

# ruff: noqa: E402

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import expect, sync_playwright

from app.domain.schemas import OfferIn
from app.persistence.database import get_connection, init_db
from app.persistence.repositories import (
    ProductRepository,
    StoreRepository,
    SupermarketRepository,
)
from app.processing.normalizer import make_content_hash, make_dedup_key
from app.processing.prices import calculate_discount_pct

FRONTEND_DIR = ROOT / "frontend"
VALID_UNTIL = datetime(2030, 1, 1, tzinfo=UTC)


def free_port() -> int:
    """Return an available TCP port on the loopback interface."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
        savegnago_id = SupermarketRepository(conn).upsert(
            slug="savegnago",
            name="Savegnago",
            website="https://www.savegnago.com.br",
            city="Sao Carlos",
        )
        jauserve_id = SupermarketRepository(conn).upsert(
            slug="jauserve",
            name="Jau Serve",
            website="https://www.jauserve.com.br",
            city="Sao Carlos",
        )
        stores = StoreRepository(conn)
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

        products = ProductRepository(conn)
        for index in range(1, 22):
            ean = f"789000000{index:04d}"
            name = f"Comparable Product {index:02d}"
            products.upsert_offer(
                build_offer(
                    name=name,
                    external_id=f"sav-{index}",
                    ean=ean,
                    category_name="Grocery",
                    category_slug="grocery",
                    current_price=Decimal("10.00") + Decimal(index),
                    supermarket_slug="savegnago",
                    store_region_key="13563-150",
                )
            )
            products.upsert_offer(
                build_offer(
                    name=name,
                    external_id=f"jau-{index}",
                    ean=ean,
                    category_name="Grocery",
                    category_slug="grocery",
                    current_price=Decimal("12.00") + Decimal(index),
                    supermarket_slug="jauserve",
                    store_region_key="13560-190",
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


def wait_for_url(url: str, timeout: float = 30.0) -> None:
    """Block until an HTTP endpoint responds successfully."""
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {url}: {last_error}")


def stop_process(process: subprocess.Popen[bytes] | None) -> None:
    """Terminate a subprocess and its process group."""
    if process is None or process.poll() is not None:
        return
    os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        process.wait(timeout=5)


def run_browser_checks(frontend_url: str) -> None:
    """Drive the comparison page and product detail with a real browser."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()

        page.goto(f"{frontend_url}/comparar", wait_until="networkidle")
        expect(page.get_by_role("heading", name="Comparar preços")).to_be_visible()
        expect(page.get_by_text("Comparable Product 01", exact=True)).to_be_visible()

        category_select = page.locator("select").first
        options = category_select.locator("option").all_inner_texts()
        assert any("Grocery" in option for option in options), options
        assert not any("Unmatched" in option for option in options), options

        page.get_by_role("checkbox", name="Jau Serve").click()
        page.wait_for_url(lambda url: "supermarket=jauserve" in url)

        page.get_by_role("button", name="Próxima").click()
        page.wait_for_url(lambda url: "offset=20" in url)
        expect(page.get_by_text("Comparable Product 21", exact=True)).to_be_visible()

        page.locator("article h2 a").first.click()
        page.wait_for_url(lambda url: "/produtos/" in url)
        expect(
            page.locator(
                "section[aria-label='Comparação de preços entre supermercados']"
            )
        ).to_be_visible()
        expect(page.get_by_text("2 supermercados", exact=True)).to_be_visible()

        context.close()
        browser.close()


def main() -> int:
    """Run the full E2E smoke test and return a process exit code."""
    if shutil.which("npm") is None:
        raise RuntimeError("npm is required to start the frontend dev server")

    with tempfile.TemporaryDirectory(prefix="ofertas-e2e-") as temporary:
        temp_dir = Path(temporary)
        db_path = temp_dir / "e2e.db"
        seed_database(db_path)

        env = os.environ.copy()
        env["DATABASE_PATH"] = str(db_path)
        env["APP_ENV"] = "test"

        api_port = free_port()
        frontend_port = free_port()
        api_url = f"http://127.0.0.1:{api_port}"
        frontend_url = f"http://127.0.0.1:{frontend_port}"
        env["API_CORS_ORIGINS"] = frontend_url

        vite_env = os.environ.copy()
        vite_env["VITE_API_BASE_URL"] = api_url

        api_log = (temp_dir / "api.log").open("wb")
        vite_log = (temp_dir / "vite.log").open("wb")
        api_process: subprocess.Popen[bytes] | None = None
        vite_process: subprocess.Popen[bytes] | None = None

        try:
            api_process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.api.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(api_port),
                ],
                cwd=ROOT,
                env=env,
                stdout=api_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            vite_process = subprocess.Popen(
                [
                    "npm",
                    "run",
                    "dev",
                    "--",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(frontend_port),
                ],
                cwd=FRONTEND_DIR,
                env=vite_env,
                stdout=vite_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

            wait_for_url(f"{api_url}/health")
            wait_for_url(f"{frontend_url}/comparar")
            run_browser_checks(frontend_url)
        except Exception:
            sys.stderr.write("\n--- API log ---\n")
            sys.stderr.write((temp_dir / "api.log").read_text(errors="replace"))
            sys.stderr.write("\n--- Vite log ---\n")
            sys.stderr.write((temp_dir / "vite.log").read_text(errors="replace"))
            raise
        finally:
            stop_process(vite_process)
            stop_process(api_process)
            api_log.close()
            vite_log.close()

    print("E2E comparison smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
