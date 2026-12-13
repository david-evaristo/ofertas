"""Textual application that orchestrates collections through the CLI."""

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from rich.markup import escape
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Footer, Header, Static
from textual.widgets.option_list import Option

from app.collectors.registry import registered_slugs
from app.config import Settings, get_settings
from app.persistence.database import connect, get_connection, init_db
from app.services.matching import MatchLevel, rebuild_comparisons
from app.services.supermarket_overview import (
    SupermarketOverview,
    global_overview,
    list_overviews,
)
from app.tui import services
from app.tui.formatting import format_result, option_label, parse_json_result, parse_log_line
from app.tui.runner import CollectionResult, CollectRunner, SubprocessCollectRunner
from app.tui.widgets import CollectionLog, CollectionMenu, SummaryPanel

ALL_SLUG = "__all__"
MISSING_SLUG = "__missing__"


@dataclass(frozen=True)
class MatchOptions:
    """Selected enrichment and comparison options from the TUI modal."""

    enrich_ean: bool = True
    use_llm: bool = True
    levels: tuple[MatchLevel, ...] = ("exact", "same_brand", "equivalent")
    supermarkets: tuple[str, ...] = ()


class MatchOptionsModal(ModalScreen[MatchOptions | None]):
    """Modal dialog allowing the user to pick which enrichment steps to run."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "cancel", "Cancelar"),
    ]

    def __init__(self, supermarket_slugs: list[str]) -> None:
        """Initialize the modal with available supermarket slugs."""
        super().__init__()
        self._supermarket_slugs = supermarket_slugs

    def compose(self) -> ComposeResult:
        """Render enrichment checkboxes and action buttons."""
        with Vertical(id="match-dialog"):
            yield Static("Opções de enriquecimento e comparação", id="match-dialog-title")
            yield Checkbox("Preencher EANs faltantes (catálogo online)", True, id="opt-ean")
            yield Checkbox("Usar Gemini (normalização semântica)", True, id="opt-llm")
            yield Checkbox("Grupos: Produto exato", True, id="opt-exact")
            yield Checkbox("Grupos: Mesma marca (por kg/L)", True, id="opt-same-brand")
            yield Checkbox("Grupos: Equivalentes (outras marcas)", True, id="opt-equivalent")
            if self._supermarket_slugs:
                yield Static("Supermercados:", id="match-dialog-markets-label")
                for slug in self._supermarket_slugs:
                    yield Checkbox(slug, True, id=f"opt-market-{slug}")
            with Horizontal(id="match-dialog-buttons"):
                yield Button("Executar", id="run-match", variant="success")
                yield Button("Cancelar", id="cancel-match", variant="error")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Return selected options or dismiss with None."""
        if event.button.id == "cancel-match":
            self.dismiss(None)
            return
        if event.button.id == "run-match":
            levels: list[MatchLevel] = []
            if self.query_one("#opt-exact", Checkbox).value:
                levels.append("exact")
            if self.query_one("#opt-same-brand", Checkbox).value:
                levels.append("same_brand")
            if self.query_one("#opt-equivalent", Checkbox).value:
                levels.append("equivalent")
            selected_markets = tuple(
                slug
                for slug in self._supermarket_slugs
                if self.query_one(f"#opt-market-{slug}", Checkbox).value
            )
            self.dismiss(
                MatchOptions(
                    enrich_ean=self.query_one("#opt-ean", Checkbox).value,
                    use_llm=self.query_one("#opt-llm", Checkbox).value,
                    levels=tuple(levels),
                    supermarkets=selected_markets,
                )
            )

    def action_cancel(self) -> None:
        """Close the modal without running comparisons."""
        self.dismiss(None)


class OfertasTui(App[None]):
    """Single-screen terminal interface for triggering supermarket collections."""

    CSS_PATH = "styles.tcss"
    TITLE = "Ofertas — Coleta"

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("enter", "collect", "Coletar"),
        Binding("c", "collect", "Coletar", show=False),
        Binding("a", "collect_all", "Todos"),
        Binding("r", "refresh", "Atualizar"),
        Binding("escape", "stop", "Parar", show=False),
        Binding("i", "init_db", "Init DB", show=False),
        Binding("b", "toggle_api", "API"),
        Binding("f", "toggle_front", "Front"),
        Binding("m", "match", "Comparar"),
        Binding("q", "quit", "Sair"),
    ]

    def __init__(
        self,
        *,
        runner: CollectRunner | None = None,
        settings: Settings | None = None,
        state_dir: Path | None = None,
        log_dir: Path | None = None,
    ) -> None:
        """Create the interface with an optional runner and settings override."""
        super().__init__()
        self._settings = settings or get_settings()
        self._runner = runner or SubprocessCollectRunner()
        self._state_dir = state_dir or services.DEFAULT_STATE_DIR
        self._log_dir = log_dir or services.DEFAULT_LOG_DIR
        self._collecting = False
        self._active_slugs: set[str] = set()
        self._services: dict[str, services.ManagedProcess] = {}

    @property
    def database_path(self) -> Path:
        """Return the SQLite path shared with the collection subprocess."""
        return self._settings.database_path

    def compose(self) -> ComposeResult:
        """Lay out the header, the two main panels, and the footer."""
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            with Vertical(id="left"):
                yield CollectionMenu(id="supermarkets")
                yield SummaryPanel(id="summary")
            yield CollectionLog(id="log")
        with Vertical(id="actions"):
            with Horizontal(classes="action-row"):
                yield Button("Coletar", id="collect", variant="success")
                yield Button("Coletar todos", id="collect-all", variant="primary")
                yield Button("Cancelar", id="cancel", variant="error")
            with Horizontal(classes="action-row"):
                yield Button("Iniciar API", id="toggle-api", variant="success")
                yield Button("Iniciar Front", id="toggle-front", variant="success")
                yield Button("Gerar comparações", id="match", variant="primary")
        yield Footer()

    def on_mount(self) -> None:
        """Focus the list, load the first overview, and set button states."""
        self.query_one(CollectionMenu).focus()
        self._reload_options(ALL_SLUG)
        self._set_button_state(collecting=False)
        self._append_markup(
            "[#A6A38E]Pronto. Selecione um supermercado e clique em Coletar.[/]"
        )
        self._attach_running_services()
        self._sync_service_buttons()

    def on_unmount(self) -> None:
        """Terminate the collection and E2E run; managed servers keep running."""
        self._runner.stop()

    def on_resize(self, event: events.Resize) -> None:
        """Stack the panels vertically on narrow terminals."""
        try:
            main = self.query_one("#main", Horizontal)
        except Exception:  # noqa: BLE001 - the layout may not exist yet
            return
        if event.size.width < 100:
            main.add_class("narrow")
        else:
            main.remove_class("narrow")

    def on_option_list_option_highlighted(
        self, event: CollectionMenu.OptionHighlighted
    ) -> None:
        """Show the summary of the newly highlighted item without collecting."""
        try:
            self._refresh_summary(event.option.id or ALL_SLUG)
        except NoMatches:
            return

    def on_collection_menu_collect_requested(
        self, event: CollectionMenu.CollectRequested
    ) -> None:
        """Collect the highlighted item when the menu asks for it."""
        self.action_collect()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Dispatch the action associated with a clicked button."""
        if event.button.id == "collect":
            self.action_collect()
        elif event.button.id == "collect-all":
            self.action_collect_all()
        elif event.button.id == "cancel":
            self.action_stop()
        elif event.button.id == "toggle-api":
            self.action_toggle_api()
        elif event.button.id == "toggle-front":
            self.action_toggle_front()
        elif event.button.id == "match":
            self.action_match()

    def _set_button_state(self, *, collecting: bool) -> None:
        """Enable collect buttons while idle and cancel only while collecting."""
        self.query_one("#collect", Button).disabled = collecting
        self.query_one("#collect-all", Button).disabled = collecting
        self.query_one("#match", Button).disabled = collecting
        self.query_one("#cancel", Button).disabled = not collecting

    # --- Servers and E2E ----------------------------------------------------

    def _attach_running_services(self) -> None:
        """Reconnect to any API or frontend servers still running from an earlier TUI."""
        specs = (
            ("api", services.DEFAULT_API_PORT, services.API_PROCESS_MARKER),
            ("front", services.DEFAULT_FRONTEND_PORT, services.FRONTEND_PROCESS_MARKER),
        )
        for key, port, marker in specs:
            attached = services.ManagedProcess.attach(
                key,
                state_dir=self._state_dir,
                on_line=lambda line, tag=key: self._service_line(tag, line),
                on_exit=lambda code, tag=key: self._service_exited(tag, code),
                expected_marker=marker,
            )
            if attached is not None:
                self._services[key] = attached
                self._append_markup(
                    f"[bold #F8ED43]▶ {key} já em execução em "
                    f"http://{services.LOCAL_HOST}:{port} (PID {attached.pid})[/]"
                )

    def _sync_service_buttons(self) -> None:
        """Reflect the running state of the servers on the buttons."""
        for key, label in (("api", "API"), ("front", "Front")):
            process = self._services.get(key)
            button = self.query_one(f"#toggle-{key}", Button)
            running = process is not None and process.running
            button.label = f"Parar {label}" if running else f"Iniciar {label}"
            button.variant = "error" if running else "success"

    def _service_line(self, tag: str, line: str) -> None:
        """Append one output line of a managed server, tolerating app shutdown."""
        try:
            self.call_from_thread(self._append_markup, f"[#7FB2FF]{tag}[/] {escape(line)}")
        except Exception:  # noqa: BLE001 - the app may already be closing
            return

    def _service_exited(self, key: str, code: int | None) -> None:
        """Report that a managed server ended and refresh the buttons."""
        def update() -> None:
            """Log the exit and refresh buttons on the UI thread."""
            suffix = f" (código {code})" if code is not None else ""
            self._append_markup(f"[#F2C46B]{key} finalizado{suffix}[/]")
            self._sync_service_buttons()

        try:
            self.call_from_thread(update)
        except Exception:  # noqa: BLE001 - the app may already be closing
            return

    def _toggle_service(self, key: str) -> None:
        """Start the named server when stopped, or stop it when running."""
        process = self._services.get(key)
        if process is not None and process.running:
            self._append_markup(f"[#F2C46B]Parando {key}…[/]")
            self._stop_service(process)
            return
        if key == "api":
            port = services.DEFAULT_API_PORT
            marker = services.API_PROCESS_MARKER
            argv, cwd = services.api_argv(port), services.PROJECT_ROOT
            env = {
                **os.environ,
                "API_CORS_ORIGINS": ",".join(
                    f"http://{host}:{services.DEFAULT_FRONTEND_PORT}"
                    for host in (services.LOCAL_HOST, "localhost")
                ),
            }
        else:
            port = services.DEFAULT_FRONTEND_PORT
            marker = services.FRONTEND_PROCESS_MARKER
            argv, cwd = services.frontend_argv(port), services.FRONTEND_DIR
            env = {
                **os.environ,
                "VITE_API_BASE_URL": "/api",
                "CI": "true",
            }
        if services.port_in_use(port):
            self._append_markup(f"[#FF9E9E]Porta {port} já está em uso[/]")
            return
        new_process = services.ManagedProcess(
            key,
            argv,
            cwd=cwd,
            env=env,
            on_line=lambda line: self._service_line(key, line),
            on_exit=lambda code: self._service_exited(key, code),
            log_dir=self._log_dir,
            state_dir=self._state_dir,
            port=port,
            process_marker=marker,
        )
        try:
            new_process.start()
        except OSError as exc:
            self._append_markup(f"[#FF9E9E]Falha ao iniciar {key}:[/] {escape(str(exc))}")
            return
        self._services[key] = new_process
        self._append_markup(
            f"[bold #F8ED43]▶ {key} iniciado em http://{services.LOCAL_HOST}:{port}[/]"
        )
        self._sync_service_buttons()

    @work(thread=True)
    def _stop_service(self, process: services.ManagedProcess) -> None:
        """Stop a server off the UI thread so the interface stays responsive."""
        process.stop()

    def action_toggle_api(self) -> None:
        """Start or stop the FastAPI backend."""
        self._toggle_service("api")

    def action_toggle_front(self) -> None:
        """Start or stop the Vite frontend dev server."""
        self._toggle_service("front")

    # --- Data loading -----------------------------------------------------

    def _read_overviews(
        self,
    ) -> tuple[SupermarketOverview, list[SupermarketOverview]] | None:
        """Read the global and per-supermarket overviews, or None without a DB."""
        path = self.database_path
        if not path.exists():
            return None
        try:
            conn = connect(path)
            try:
                return global_overview(conn), list_overviews(conn)
            finally:
                conn.close()
        except sqlite3.Error:
            return None

    def _reload_options(self, select_id: str | None = None) -> None:
        """Rebuild the supermarket list and refresh the selected summary."""
        menu = self.query_one(CollectionMenu)
        current = select_id or self._current_id()
        data = self._read_overviews()

        menu.clear_options()
        if data is None:
            menu.add_option(Option("Banco não inicializado", id=MISSING_SLUG, disabled=True))
            menu.highlighted = 0
            self._refresh_summary(ALL_SLUG)
            return

        global_ov, overviews = data
        menu.add_option(
            Option(
                option_label(global_ov, active=bool(self._active_slugs)),
                id=ALL_SLUG,
            )
        )
        for overview in overviews:
            menu.add_option(
                Option(
                    option_label(
                        overview,
                        active=overview.slug in self._active_slugs,
                    ),
                    id=overview.slug or ALL_SLUG,
                )
            )

        ids = [ALL_SLUG, *(overview.slug for overview in overviews)]
        menu.highlighted = ids.index(current) if current in ids else 0
        self._refresh_summary(self._current_id())

    def _current_id(self) -> str:
        """Return the id of the highlighted option."""
        menu = self.query_one(CollectionMenu)
        if menu.highlighted is None:
            return ALL_SLUG
        return menu.get_option_at_index(menu.highlighted).id or ALL_SLUG

    def _refresh_summary(self, slug: str) -> None:
        """Read one overview and render it in the summary panel."""
        try:
            panel = self.query_one(SummaryPanel)
        except NoMatches:
            return
        if not self.database_path.exists():
            panel.update(
                "[bold #FF9E9E]Banco não inicializado[/]\n\n"
                f"[#A6A38E]{escape(str(self.database_path))}[/]\n"
                "Pressione i para criar o schema."
            )
            return

        try:
            conn = connect(self.database_path)
            try:
                overview = self._overview_for(conn, slug)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            panel.update(f"[bold #FF9E9E]Banco não inicializado[/]\n{escape(str(exc))}")
            return

        panel.show_overview(
            overview,
            self.database_path,
            active=(
                bool(self._active_slugs)
                if slug == ALL_SLUG
                else slug in self._active_slugs
            ),
        )

    def _overview_for(self, conn: sqlite3.Connection, slug: str) -> SupermarketOverview:
        """Return the overview for one slug, falling back to zeros."""
        if slug == ALL_SLUG:
            return global_overview(conn)
        for overview in list_overviews(conn):
            if overview.slug == slug:
                return overview
        return SupermarketOverview(
            slug=slug,
            name=slug,
            stores=0,
            categories=0,
            products=0,
            active_offers=0,
            last_run=None,
        )

    # --- Actions ----------------------------------------------------------

    def action_collect(self) -> None:
        """Collect the highlighted supermarket, or every one for `Todos`."""
        if self._collecting:
            return
        slug = self._current_id()
        if slug == ALL_SLUG:
            self.action_collect_all()
        elif slug != MISSING_SLUG:
            self._start_collection([slug])

    def action_collect_all(self) -> None:
        """Collect every registered supermarket in sequence."""
        if self._collecting:
            return
        self._start_collection(registered_slugs())

    def action_refresh(self) -> None:
        """Reload the list and summary without collecting."""
        if self._collecting:
            return
        self._reload_options(self._current_id())
        self._append_markup("[#9BE8B4]Lista e resumo atualizados[/]")

    def action_stop(self) -> None:
        """Terminate the collection process currently running."""
        if not self._collecting:
            return
        self._append_markup("[#F2C46B]Interrompendo a coleta…[/]")
        self._runner.stop()

    def action_init_db(self) -> None:
        """Create the SQLite schema when the database is missing."""
        if self._collecting:
            return
        try:
            with get_connection(self.database_path) as conn:
                init_db(conn)
        except sqlite3.Error as exc:
            self._append_markup(f"[#FF9E9E]Falha ao inicializar o banco:[/] {escape(str(exc))}")
            return
        self._append_markup(f"[#9BE8B4]Banco inicializado em[/] {escape(str(self.database_path))}")
        self._reload_options(self._current_id())

    def action_match(self) -> None:
        """Open the enrichment and comparison options modal."""
        if self._collecting:
            return
        if not self.database_path.exists():
            self._append_markup(
                "[#FF9E9E]Banco não inicializado.[/] Pressione i ou rode a coleta primeiro."
            )
            return
        slugs: list[str] = []
        try:
            with get_connection(self.database_path) as conn:
                rows = conn.execute("SELECT slug FROM supermarkets ORDER BY slug ASC").fetchall()
                slugs = [str(row["slug"]) for row in rows]
        except sqlite3.Error:
            slugs = []
        self.push_screen(MatchOptionsModal(slugs), self._on_match_options_selected)

    def _on_match_options_selected(self, options: MatchOptions | None) -> None:
        """Start the matching worker with the options chosen in the modal."""
        if options is None or self._collecting:
            return
        if not options.enrich_ean and not options.levels:
            self._append_markup("[#F2C46B]Nenhuma opção selecionada.[/]")
            return
        self._collecting = True
        self._set_button_state(collecting=True)
        self._append_markup("[#9BE8B4]Gerando grupos de comparação…[/]")
        self._run_match_worker(options)

    @work(thread=True, exclusive=True)
    def _run_match_worker(self, options: MatchOptions) -> None:
        """Execute `rebuild_comparisons` in a background thread and log results."""
        build_groups = bool(options.levels)
        try:
            with get_connection(self.database_path) as conn:
                init_db(conn)
                report = rebuild_comparisons(
                    conn,
                    self._settings,
                    use_llm=options.use_llm,
                    enrich_ean=options.enrich_ean,
                    normalize=build_groups,
                    build_groups=build_groups,
                    levels=options.levels if build_groups else None,
                    supermarkets=options.supermarkets or None,
                )
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(
                self._append_markup,
                f"[#FF9E9E]Erro ao gerar comparações:[/] {escape(str(exc))}",
            )
            self.call_from_thread(self._finish_match_worker)
            return

        summary = (
            f"[#9BE8B4]Comparação concluída:[/] "
            f"produtos={report.products_total}, "
            f"eans={report.eans_backfilled}, "
            f"cache={report.cache_hits}, "
            f"llm={report.llm_normalized}, "
            f"det={report.deterministic_normalized}, "
            f"exatos={report.exact_groups}, "
            f"mesma_marca={report.same_brand_groups}, "
            f"equivalentes={report.equivalent_groups}"
        )
        self.call_from_thread(self._append_markup, summary)
        self.call_from_thread(self._finish_match_worker)

    def _finish_match_worker(self) -> None:
        """Restore TUI idle state and refresh summary after matching."""
        self._collecting = False
        self._set_button_state(collecting=False)
        self._reload_options(self._current_id())

    def action_quit(self) -> None:
        """Stop any running collection and leave the interface."""
        if self._collecting:
            self._runner.stop()
        self.exit()

    # --- Collection worker ------------------------------------------------

    def _start_collection(self, slugs: list[str]) -> None:
        """Mark the interface busy and start the collection worker."""
        if not slugs:
            self._append_markup("[#F2C46B]Nenhum supermercado registrado[/]")
            return
        self._collecting = True
        self._active_slugs = set(slugs)
        menu = self.query_one(CollectionMenu)
        menu.disabled = True
        self._set_button_state(collecting=True)
        self.sub_title = f"coletando {', '.join(slugs)}…"
        self._append_markup(
            f"[bold #F8ED43]▶ Coleta iniciada:[/] [#E5E2DA]{escape(', '.join(slugs))}[/]"
        )
        self._run_collection(slugs)

    @work(thread=True, exclusive=True)
    def _run_collection(self, slugs: list[str]) -> None:
        """Run each slug in the worker thread and stream its lines to the UI."""
        results: list[CollectionResult] = []
        for slug in slugs:
            self.call_from_thread(
                self._append_markup,
                f"[bold #F8ED43]▶ {escape(slug)}[/]",
            )
            try:
                result = self._runner.run(
                    slug,
                    lambda line: self.call_from_thread(self._append_line, line),
                )
            except Exception as exc:  # noqa: BLE001 - surface any runner failure in the UI
                result = CollectionResult(
                    slug=slug,
                    status="failed",
                    exit_code=1,
                    error=str(exc),
                )
            results.append(result)
            self.call_from_thread(self._append_markup, self._result_markup(result))

        self.call_from_thread(self._finish_collection, results)

    def _result_markup(self, result: CollectionResult) -> str:
        """Render the outcome of one collection as a log line."""
        markup = format_result(
            {
                "status": result.status,
                "items_found": result.items_found,
                "items_new": result.items_new,
                "items_updated": result.items_updated,
                "items_deactivated": result.items_deactivated,
                "parse_errors": result.parse_errors,
                "run_id": result.run_id if result.run_id is not None else "—",
            }
        )
        if result.error:
            markup += f"\n[#FF9E9E]{escape(result.error)}[/]"
        return markup

    def _finish_collection(self, results: list[CollectionResult]) -> None:
        """Restore the interface and reload data after all collections finish."""
        self._collecting = False
        self._active_slugs.clear()
        menu = self.query_one(CollectionMenu)
        menu.disabled = False
        menu.focus()
        self._set_button_state(collecting=False)
        self.sub_title = ""

        failures = [result for result in results if result.status != "success"]
        if failures:
            self._append_markup(
                f"[#F2C46B]{len(failures)} coleta(s) sem status ok[/]"
            )
        self._reload_options(self._current_id())

    def _append_line(self, line: str) -> None:
        """Format one raw CLI line and append it to the log panel."""
        payload = parse_json_result(line)
        if payload is not None:
            self._append_markup(format_result(payload))
        else:
            self._append_markup(parse_log_line(line))

    def _append_markup(self, markup: str) -> None:
        """Append an already-formatted markup line to the log panel."""
        try:
            log = self.query_one(CollectionLog)
        except NoMatches:
            return
        log.write_line(markup)
