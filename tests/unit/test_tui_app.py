"""Tests for the Textual collection interface using a fake runner."""

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import Button

from app.config import Settings
from app.persistence.database import connect, init_db
from app.tui import services
from app.tui.app import ALL_SLUG, OfertasTui
from app.tui.runner import CollectionResult
from app.tui.widgets import CollectionLog, CollectionMenu, SummaryPanel


def _seed_database(path: Path) -> None:
    """Create a minimal catalog with one collected supermarket."""
    conn = connect(path)
    try:
        init_db(conn)
        conn.execute(
            """
            INSERT INTO supermarkets (slug, name, website, city)
            VALUES ('savegnago', 'Savegnago', 'https://example.test', 'Sao Carlos')
            """
        )
        conn.execute(
            """
            INSERT INTO stores (supermarket_id, name, city, region_key)
            VALUES (1, 'Savegnago Sao Carlos', 'Sao Carlos', '13563-150')
            """
        )
        conn.execute("INSERT INTO categories (name, slug) VALUES ('Bebidas', 'bebidas')")
        conn.execute(
            """
            INSERT INTO products (supermarket_id, name, unit, category_id, dedup_key)
            VALUES (1, 'Refrigerante', 'un', 1, 'refrigerante')
            """
        )
        conn.execute(
            """
            INSERT INTO offers (product_id, current_price, is_active, source_url, content_hash)
            VALUES (1, 9.9, 1, 'https://example.test/offer', 'hash')
            """
        )
        conn.execute(
            """
            INSERT INTO scrape_runs (supermarket_id, started_at, finished_at, status, items_found)
            VALUES (1, '2026-12-12T10:00:00Z', '2026-12-12T10:01:00Z', 'success', 1)
            """
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Provide settings pointing to a seeded temporary database."""
    path = tmp_path / "offers.db"
    _seed_database(path)
    return Settings(_env_file=None, database_path=path)  # type: ignore[call-arg]


class FakeRunner:
    """Record collection requests and return a successful result immediately."""

    def __init__(self) -> None:
        """Start with no recorded calls."""
        self.calls: list[str] = []
        self.stopped = False

    def run(self, slug: str, on_line: Callable[[str], None]) -> CollectionResult:
        """Record the slug and stream a representative log line."""
        self.calls.append(slug)
        on_line(
            "2026-12-12 14:32:01 | INFO     | app.services.ingestion | Persisted 1/1"
        )
        return CollectionResult(
            slug=slug,
            status="success",
            exit_code=0,
            items_found=1,
            items_new=1,
            run_id=1,
        )

    def stop(self) -> None:
        """Record that a stop was requested."""
        self.stopped = True


class BlockingRunner(FakeRunner):
    """Hold the collection open until the interface requests a stop."""

    def __init__(self) -> None:
        """Create the synchronization primitives used by the worker."""
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, slug: str, on_line: Callable[[str], None]) -> CollectionResult:
        """Block until `stop` releases the runner."""
        self.calls.append(slug)
        on_line("2026-12-12 14:32:01 | INFO     | app.services.ingestion | Starting")
        self.started.set()
        self.release.wait(timeout=5)
        return CollectionResult(slug=slug, status="success", exit_code=0)

    def stop(self) -> None:
        """Release the blocked run."""
        self.stopped = True
        self.release.set()


async def _settle(pilot: Pilot, predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    """Pump the app until the predicate holds or the timeout expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.02)
        if predicate():
            return
    raise AssertionError("Condition was not met before the timeout")


def _option_ids(app: OfertasTui) -> list[str]:
    """Return the ids of every option in the supermarket list."""
    menu = app.query_one(CollectionMenu)
    return [
        menu.get_option_at_index(index).id or ""
        for index in range(menu.option_count)
    ]


@pytest.fixture
def tui_app_factory(
    settings: Settings, tmp_path: Path
) -> Callable[[FakeRunner], OfertasTui]:
    """Build an OfertasTui instance isolated to `tmp_path` state and log directories."""

    def factory(runner: FakeRunner) -> OfertasTui:
        """Create the TUI with isolated service directories."""
        return OfertasTui(
            runner=runner,
            settings=settings,
            state_dir=tmp_path / "run",
            log_dir=tmp_path / "logs",
        )

    return factory


async def test_lists_every_supermarket_plus_all(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Show the synthetic `Todos` item followed by registered slugs."""
    app = tui_app_factory(FakeRunner())

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        assert _option_ids(app) == [
            ALL_SLUG,
            "jauserve",
            "jauserve-physical",
            "savegnago",
            "savegnago-physical",
            "supertonin",
            "supertonin-physical",
        ]


async def test_highlighting_updates_summary_without_collecting(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Move the selection and refresh the summary without running a collector."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        summary = app.query_one(SummaryPanel)

        await pilot.press("down")
        await pilot.pause()

        assert app._current_id() == "jauserve"
        assert runner.calls == []
        assert "Jau Serve" in str(summary.render())


async def test_enter_collects_only_the_highlighted_supermarket(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Collect the highlighted slug when Enter is pressed."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("down")

        await pilot.press("enter")
        await _settle(pilot, lambda: not app._collecting and bool(runner.calls))

        assert runner.calls == ["jauserve-physical"]


async def test_log_panel_renders_streamed_lines(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Render streamed CLI lines as text without leaking markup tags."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("down")

        await pilot.click("#collect")
        await _settle(pilot, lambda: not app._collecting and bool(runner.calls))
        await pilot.pause()

        log = app.query_one(CollectionLog)
        text = "\n".join(str(line) for line in log.lines)

        assert "Pronto." in text
        assert "Persisted 1/1" in text
        assert "▶ jauserve-physical" in text
        assert "[bold" not in text
        assert "[#7BFCFF]" not in text


async def test_collect_all_runs_every_slug_in_order(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Collect every registered physical flyer collector in sequence with `a`."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        await pilot.press("a")
        await _settle(pilot, lambda: not app._collecting and len(runner.calls) == 3)

        assert runner.calls == [
            "jauserve-physical",
            "savegnago-physical",
            "supertonin-physical",
        ]


async def test_clicking_an_option_does_not_collect(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Move the highlight on click but only collect through keyboard actions."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        menu = app.query_one(CollectionMenu)

        await pilot.click(menu, offset=(5, 2))
        await pilot.pause()

        assert app._current_id() == "jauserve-physical"
        assert runner.calls == []


async def test_actions_are_disabled_while_collecting(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Ignore refresh and collect-all while a collection is in progress."""
    runner = BlockingRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("enter")
        await _settle(pilot, runner.started.is_set)

        assert app._collecting is True
        assert app.query_one(CollectionMenu).disabled is True
        assert app.query_one("#collect", Button).disabled is True
        assert app.query_one("#enrich", Button).disabled is True
        assert app.query_one("#standardize", Button).disabled is True
        assert app.query_one("#cancel", Button).disabled is False

        await pilot.press("a")
        await pilot.press("r")
        await pilot.pause(0.1)
        assert runner.calls == ["jauserve-physical"]

        await pilot.press("escape")
        await _settle(pilot, lambda: not app._collecting)

        assert runner.stopped is True
        assert app.query_one(CollectionMenu).disabled is False
        assert app.query_one("#collect", Button).disabled is False
        assert app.query_one("#cancel", Button).disabled is True


async def test_button_collects_the_highlighted_supermarket(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Collect the highlighted supermarket when the Collect button is pressed."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("down")

        await pilot.click("#collect")
        await _settle(pilot, lambda: not app._collecting and bool(runner.calls))

        assert runner.calls == ["jauserve-physical"]


async def test_cancel_button_stops_the_running_collection(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Stop the running collection when the Cancel button is pressed."""
    runner = BlockingRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.click("#collect")
        await _settle(pilot, runner.started.is_set)

        assert app.query_one("#cancel", Button).disabled is False

        await pilot.click("#cancel")
        await _settle(pilot, lambda: not app._collecting)

        assert runner.stopped is True
        assert runner.calls == ["jauserve-physical"]


async def test_narrow_terminal_stacks_the_panels(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Apply the `narrow` class below 100 columns."""
    app = tui_app_factory(FakeRunner())

    async with app.run_test(size=(80, 40)) as pilot:
        await pilot.pause()

        main = app.query_one("#main")
        assert main.has_class("narrow")


async def test_on_mount_reconnects_running_service_and_can_stop_it(
    settings: Settings, tmp_path: Path
) -> None:
    """Detect a previously started service on mount, update its button, and stop it."""
    state_dir = tmp_path / "run"
    log_dir = tmp_path / "logs"
    script = (
        "import ctypes, time;"
        f"ctypes.CDLL(None).prctl(15, b'{services.API_PROCESS_MARKER}', 0, 0, 0);"
        "print('service-ready', flush=True);"
        "time.sleep(30)"
    )
    starter = services.ManagedProcess(
        "api",
        [sys.executable, "-c", script],
        cwd=tmp_path,
        on_line=lambda _line: None,
        log_dir=log_dir,
        state_dir=state_dir,
        port=services.DEFAULT_API_PORT,
        process_marker=services.API_PROCESS_MARKER,
    )
    starter.start()
    try:
        app = OfertasTui(
            runner=FakeRunner(),
            settings=settings,
            state_dir=state_dir,
            log_dir=log_dir,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            api_button = app.query_one("#toggle-api", Button)
            front_button = app.query_one("#toggle-front", Button)

            assert str(api_button.label) == "Parar API"
            assert api_button.variant == "error"
            assert str(front_button.label) == "Iniciar Front"
            assert front_button.variant == "success"

            log_text = "\n".join(str(line) for line in app.query_one(CollectionLog).lines)
            assert "api já em execução" in log_text

            await pilot.click("#toggle-api")
            await _settle(pilot, lambda: str(api_button.label) == "Iniciar API")
            assert api_button.variant == "success"
            assert not (state_dir / "api.json").exists()
    finally:
        starter.stop(grace=1.0)


async def test_tui_enrich_and_standardize_buttons(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Run Enrich and Standardize directly from the TUI buttons and log summaries."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.click("#enrich")
        await _settle(pilot, lambda: not app._collecting)

        await pilot.click("#standardize")
        await _settle(pilot, lambda: not app._collecting)

        log_text = "\n".join(str(line) for line in app.query_one(CollectionLog).lines)
        assert "Enriquecimento concluído:" in log_text
        assert "Padronização concluída:" in log_text


async def test_tui_catalog_sync_buttons_and_log_shortcuts(
    tui_app_factory: Callable[[FakeRunner], OfertasTui],
) -> None:
    """Verify new buttons exist and `v`/`l` shortcuts toggle service logs and clear log."""
    runner = FakeRunner()
    app = tui_app_factory(runner)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.query_one("#sync-catalog", Button) is not None
        assert app.query_one("#pipeline", Button) is not None

        await pilot.press("v")
        assert app._show_service_logs is False
        await pilot.press("v")
        assert app._show_service_logs is True

        assert len(app.query_one(CollectionLog).lines) > 0
        await pilot.press("l")
        assert len(app.query_one(CollectionLog).lines) == 0
