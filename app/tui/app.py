"""Textual application that orchestrates collections through the CLI."""

import asyncio
import os
import sqlite3
import threading
from pathlib import Path
from typing import ClassVar

from rich.markup import escape
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Button, Footer, Header, ProgressBar
from textual.widgets.option_list import Option

from app.collectors.registry import registered_slugs
from app.config import Settings, get_settings
from app.persistence.database import connect, get_connection, init_db
from app.services.enrichment import enrich_active_products
from app.services.jauserve_catalog_sync import sync_jauserve_catalog
from app.services.savegnago_catalog_sync import (
    get_sitemap_cache_age_seconds,
    sync_savegnago_catalog,
)
from app.services.standardization import standardize_active_products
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
CATALOG_SYNC_SLUGS: tuple[str, ...] = ("savegnago", "jauserve")


def _physical_slugs() -> list[str]:
    """Return all registered physical flyer collector slugs in order."""
    return [slug for slug in registered_slugs() if slug.endswith("-physical")]


def _to_physical_slug(slug: str) -> str:
    """Resolve a supermarket slug to its physical flyer collector slug when registered."""
    if slug.endswith("-physical"):
        return slug
    candidate = f"{slug}-physical"
    return candidate if candidate in registered_slugs() else slug


class OfertasTui(App[None]):
    """Single-screen terminal interface for triggering supermarket pipeline steps."""

    CSS_PATH = "styles.tcss"
    TITLE = "Ofertas — Pipeline"

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("enter", "collect", "Coletar PDF"),
        Binding("c", "collect", "Coletar PDF", show=False),
        Binding("a", "collect_all", "Coletar todos", show=False),
        Binding("s", "sync_catalog", "Sinc. Catálogo"),
        Binding("e", "enrich", "Enriquecer"),
        Binding("p", "standardize", "Padronizar"),
        Binding("g", "pipeline", "Pipeline", show=False),
        Binding("r", "refresh", "Atualizar"),
        Binding("l", "clear_log", "Limpar log"),
        Binding("v", "toggle_service_logs", "Logs API/Front"),
        Binding("escape", "stop", "Parar", show=False),
        Binding("i", "init_db", "Init DB", show=False),
        Binding("b", "toggle_api", "API"),
        Binding("f", "toggle_front", "Front"),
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
        self._stop_event = threading.Event()
        self._active_slugs: set[str] = set()
        self._services: dict[str, services.ManagedProcess] = {}
        self._show_service_logs = True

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
        yield ProgressBar(id="progress", show_eta=False, classes="hidden")
        with Vertical(id="actions"):
            with Horizontal(classes="action-row"):
                yield Button("Coletar PDF", id="collect", variant="success")
                yield Button("Sinc. Catálogo", id="sync-catalog", variant="primary")
                yield Button("Enriquecer", id="enrich", variant="primary")
                yield Button("Padronizar", id="standardize", variant="primary")
                yield Button("Pipeline", id="pipeline", variant="primary")
            with Horizontal(classes="action-row"):
                yield Button("Cancelar", id="cancel", variant="error")
                yield Button("Iniciar API", id="toggle-api", variant="success")
                yield Button("Iniciar Front", id="toggle-front", variant="success")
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
        elif event.button.id == "sync-catalog":
            self.action_sync_catalog()
        elif event.button.id == "enrich":
            self.action_enrich()
        elif event.button.id == "standardize":
            self.action_standardize()
        elif event.button.id == "pipeline":
            self.action_pipeline()
        elif event.button.id == "cancel":
            self.action_stop()
        elif event.button.id == "toggle-api":
            self.action_toggle_api()
        elif event.button.id == "toggle-front":
            self.action_toggle_front()

    def _set_button_state(self, *, collecting: bool) -> None:
        """Enable pipeline buttons while idle and cancel only while running."""
        for button_id in ("#collect", "#sync-catalog", "#enrich", "#standardize", "#pipeline"):
            self.query_one(button_id, Button).disabled = collecting
        self.query_one("#cancel", Button).disabled = not collecting

    def _enter_busy_state(self, sub_title: str) -> None:
        """Lock menu/buttons, reset stop event, and show status subtitle."""
        self._collecting = True
        self._stop_event.clear()
        self.query_one(CollectionMenu).disabled = True
        self._set_button_state(collecting=True)
        self.sub_title = sub_title

    def _exit_busy_state(self) -> None:
        """Restore idle UI controls and hide the progress bar."""
        self._collecting = False
        self._active_slugs.clear()
        menu = self.query_one(CollectionMenu)
        menu.disabled = False
        menu.focus()
        self._set_button_state(collecting=False)
        self.sub_title = ""
        try:
            bar = self.query_one("#progress", ProgressBar)
        except NoMatches:
            return
        bar.add_class("hidden")

    def _update_progress(self, current: int, total: int, label: str | None = None) -> None:
        """Show and update the compact progress bar during multi-item jobs."""
        if total <= 0:
            return
        try:
            bar = self.query_one("#progress", ProgressBar)
        except NoMatches:
            return
        bar.remove_class("hidden")
        bar.update(total=total, progress=current)
        if label:
            self.sub_title = label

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
        if not self._show_service_logs:
            return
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
            sitemap_cache_age_seconds=get_sitemap_cache_age_seconds(
                self._settings.savegnago_sitemap_cache_path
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
        """Collect PDF flyers for the highlighted supermarket, or every one for `Todos`."""
        if self._collecting:
            return
        slug = self._current_id()
        if slug == ALL_SLUG:
            self.action_collect_all()
        elif slug != MISSING_SLUG:
            self._start_collection([_to_physical_slug(slug)])

    def action_collect_all(self) -> None:
        """Collect every registered physical flyer collector in sequence."""
        if self._collecting:
            return
        self._start_collection(_physical_slugs())

    def action_refresh(self) -> None:
        """Reload the list and summary without collecting."""
        if self._collecting:
            return
        self._reload_options(self._current_id())
        self._append_markup("[#9BE8B4]Lista e resumo atualizados[/]")

    def action_stop(self) -> None:
        """Terminate the pipeline process currently running."""
        if not self._collecting:
            return
        self._stop_event.set()
        self._append_markup("[#F2C46B]Interrompendo o processo…[/]")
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

    def _selected_supermarkets(self) -> list[str] | None:
        """Return the highlighted supermarket slug list, or None for `Todos`."""
        slug = self._current_id()
        if slug in (ALL_SLUG, MISSING_SLUG):
            return None
        return [slug.removesuffix("-physical")]

    def action_clear_log(self) -> None:
        """Clear all lines from the log panel."""
        try:
            self.query_one(CollectionLog).clear()
        except NoMatches:
            return

    def action_toggle_service_logs(self) -> None:
        """Toggle streaming of API/Frontend server output into the main log."""
        self._show_service_logs = not self._show_service_logs
        state = "visíveis" if self._show_service_logs else "ocultos"
        self._append_markup(f"[#A6A38E]Logs de API/Front {state}[/]")

    def _catalog_sync_targets(
        self, supermarkets: list[str] | None = None
    ) -> list[str]:
        """Return the supermarkets whose catalog can be synchronized."""
        selected = supermarkets if supermarkets is not None else self._selected_supermarkets()
        candidates = list(selected) if selected is not None else list(CATALOG_SYNC_SLUGS)
        targets: list[str] = []
        for slug in candidates:
            base = slug.removesuffix("-physical")
            if base in CATALOG_SYNC_SLUGS and base not in targets:
                targets.append(base)
        return targets

    def _sync_catalog_for(self, slug: str, progress_label: str) -> str:
        """Synchronize one supermarket catalog and return a summary markup line."""
        with get_connection(self.database_path) as conn:
            init_db(conn)
            if slug == "jauserve":
                report = asyncio.run(
                    sync_jauserve_catalog(
                        conn,
                        self._settings,
                        on_progress=lambda cur, tot, _msg: self.call_from_thread(
                            self._update_progress,
                            cur,
                            tot,
                            f"{progress_label} ({cur}/{tot})…",
                        ),
                        on_log=lambda msg: self.call_from_thread(
                            self._append_markup, f"[#A6A38E]{escape(msg)}[/]"
                        ),
                        should_stop=self._stop_event.is_set,
                    )
                )
                return (
                    f"[#9BE8B4]Catálogo Jau Serve:[/] "
                    f"buscados={report.pdp_fetched}, "
                    f"rejeitados={report.pdp_rejected}, "
                    f"atualizados={report.products_updated}, "
                    f"marca={report.brand_added}, "
                    f"ean={report.ean_added}, "
                    f"categoria={report.category_added}"
                )
            report = asyncio.run(
                sync_savegnago_catalog(
                    conn,
                    self._settings,
                    on_progress=lambda cur, tot, _msg: self.call_from_thread(
                        self._update_progress,
                        cur,
                        tot,
                        f"{progress_label} ({cur}/{tot})…",
                    ),
                    on_log=lambda msg: self.call_from_thread(
                        self._append_markup, f"[#A6A38E]{escape(msg)}[/]"
                    ),
                    should_stop=self._stop_event.is_set,
                )
            )
            return (
                f"[#9BE8B4]Catálogo Savegnago:[/] "
                f"sitemap={report.sitemap_urls_loaded}, "
                f"casados={report.sitemap_matched}, "
                f"buscados={report.pdp_fetched}, "
                f"referencia={report.reference_upserted}, "
                f"atualizados={report.products_updated}"
            )

    def action_sync_catalog(self) -> None:
        """Synchronize `catalog_reference` from the official supermarket sites."""
        if self._collecting:
            return
        if not self.database_path.exists():
            self._append_markup(
                "[#FF9E9E]Banco não inicializado.[/] Pressione i ou rode a coleta primeiro."
            )
            return
        targets = self._catalog_sync_targets()
        if not targets:
            self._append_markup(
                "[#F2C46B]Sinc. Catálogo disponível apenas para Savegnago e Jau Serve.[/]"
            )
            return
        label = ", ".join(targets)
        self._enter_busy_state(f"sincronizando catálogo {label}…")
        self._append_markup(
            f"[#9BE8B4]Sincronizando catálogo do site ({escape(label)})…[/]"
        )
        self._run_sync_catalog_worker(targets)

    @work(thread=True, exclusive=True)
    def _run_sync_catalog_worker(self, targets: list[str]) -> None:
        """Execute the catalog synchronization for every selected supermarket."""
        try:
            for slug in targets:
                if self._stop_event.is_set():
                    break
                summary = self._sync_catalog_for(slug, progress_label="sinc. catálogo")
                self.call_from_thread(self._append_markup, summary)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(
                self._append_markup,
                f"[#FF9E9E]Erro ao sincronizar catálogo:[/] {escape(str(exc))}",
            )
        finally:
            self.call_from_thread(self._finish_pipeline_worker)


    def action_enrich(self) -> None:
        """Enrich active products missing EAN or image_url for the selected supermarket."""
        if self._collecting:
            return
        if not self.database_path.exists():
            self._append_markup(
                "[#FF9E9E]Banco não inicializado.[/] Pressione i ou rode a coleta primeiro."
            )
            return
        supermarkets = self._selected_supermarkets()
        scope = supermarkets[0] if supermarkets else "todos"
        self._enter_busy_state(f"enriquecendo {scope}…")
        self._append_markup(f"[#9BE8B4]Enriquecendo produtos ativos ({escape(scope)})…[/]")
        self._run_enrich_worker(supermarkets)

    @work(thread=True, exclusive=True)
    def _run_enrich_worker(self, supermarkets: list[str] | None) -> None:
        """Execute `enrich_active_products` in a background thread and log results."""
        try:
            with get_connection(self.database_path) as conn:
                init_db(conn)
                report = enrich_active_products(
                    conn,
                    self._settings,
                    supermarkets=supermarkets,
                    on_progress=lambda msg: self.call_from_thread(
                        self._append_markup, f"[#A6A38E]{escape(msg)}[/]"
                    ),
                    should_stop=self._stop_event.is_set,
                )
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(
                self._append_markup,
                f"[#FF9E9E]Erro ao enriquecer:[/] {escape(str(exc))}",
            )
            self.call_from_thread(self._finish_pipeline_worker)
            return

        summary = (
            f"[#9BE8B4]Enriquecimento concluído:[/] "
            f"verificados={report.active_products_checked}, "
            f"ean_local={report.eans_added_local}, "
            f"ean_off={report.eans_added_remote}, "
            f"imagens={report.images_added}, "
            f"nao_encontrados={report.not_found}, "
            f"ambiguos={report.ambiguous}"
        )
        self.call_from_thread(self._append_markup, summary)
        self.call_from_thread(self._finish_pipeline_worker)

    def action_standardize(self) -> None:
        """Standardize active products for dynamic comparison."""
        if self._collecting:
            return
        if not self.database_path.exists():
            self._append_markup(
                "[#FF9E9E]Banco não inicializado.[/] Pressione i ou rode a coleta primeiro."
            )
            return
        supermarkets = self._selected_supermarkets()
        scope = supermarkets[0] if supermarkets else "todos"
        self._enter_busy_state(f"padronizando {scope}…")
        self._append_markup(f"[#9BE8B4]Padronizando produtos ativos ({escape(scope)})…[/]")
        self._run_standardize_worker(supermarkets)

    @work(thread=True, exclusive=True)
    def _run_standardize_worker(self, supermarkets: list[str] | None) -> None:
        """Execute `standardize_active_products` in a background thread and log results."""
        try:
            with get_connection(self.database_path) as conn:
                init_db(conn)
                report = standardize_active_products(
                    conn,
                    self._settings,
                    supermarkets=supermarkets,
                    on_progress=lambda msg: self.call_from_thread(
                        self._append_markup, f"[#A6A38E]{escape(msg)}[/]"
                    ),
                    should_stop=self._stop_event.is_set,
                )
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(
                self._append_markup,
                f"[#FF9E9E]Erro ao padronizar:[/] {escape(str(exc))}",
            )
            self.call_from_thread(self._finish_pipeline_worker)
            return

        summary = (
            f"[#9BE8B4]Padronização concluída:[/] "
            f"produtos={report.products_total}, "
            f"cache={report.cache_hits}, "
            f"llm={report.llm_normalized}, "
            f"det={report.deterministic_normalized}"
        )
        self.call_from_thread(self._append_markup, summary)
        self.call_from_thread(self._finish_pipeline_worker)

    def action_pipeline(self) -> None:
        """Run collect, catalog sync, enrich, and standardize in sequence."""
        if self._collecting:
            return
        slug = self._current_id()
        if slug == MISSING_SLUG:
            return
        collect_slugs = (
            _physical_slugs() if slug == ALL_SLUG else [_to_physical_slug(slug)]
        )
        supermarkets = self._selected_supermarkets()
        scope = supermarkets[0] if supermarkets else "todos"
        self._active_slugs = set(collect_slugs)
        self._enter_busy_state(f"pipeline {scope}…")
        self._append_markup(
            f"[bold #F8ED43]▶ Pipeline completo iniciado ({escape(scope)})[/]"
        )
        self._run_pipeline_worker(collect_slugs, supermarkets)

    @work(thread=True, exclusive=True)
    def _run_pipeline_worker(
        self,
        collect_slugs: list[str],
        supermarkets: list[str] | None,
    ) -> None:
        """Execute collect -> sync-catalog -> enrich -> standardize sequentially."""
        for index, slug in enumerate(collect_slugs, start=1):
            if self._stop_event.is_set():
                break
            self.call_from_thread(
                self._update_progress,
                index,
                max(1, len(collect_slugs)),
                f"pipeline: coletando {slug}…",
            )
            self.call_from_thread(
                self._append_markup, f"[bold #F8ED43]▶ Coletando {escape(slug)}[/]"
            )
            try:
                result = self._runner.run(
                    slug,
                    lambda line: self.call_from_thread(self._append_line, line),
                )
            except Exception as exc:  # noqa: BLE001
                result = CollectionResult(
                    slug=slug, status="failed", exit_code=1, error=str(exc)
                )
            self.call_from_thread(self._append_markup, self._result_markup(result))

        if not self._stop_event.is_set():
            for slug in self._catalog_sync_targets(supermarkets):
                if self._stop_event.is_set():
                    break
                self.call_from_thread(
                    self._append_markup,
                    f"[#9BE8B4]▶ Sincronizando catálogo {escape(slug)}…[/]",
                )
                try:
                    summary = self._sync_catalog_for(
                        slug, progress_label="pipeline: catálogo"
                    )
                    self.call_from_thread(self._append_markup, summary)
                except Exception as exc:  # noqa: BLE001
                    self.call_from_thread(
                        self._append_markup,
                        f"[#FF9E9E]Erro no catálogo:[/] {escape(str(exc))}",
                    )

        if not self._stop_event.is_set():
            self.call_from_thread(
                self._append_markup, "[#9BE8B4]▶ Enriquecendo produtos ativos…[/]"
            )
            try:
                with get_connection(self.database_path) as conn:
                    init_db(conn)
                    enrich_report = enrich_active_products(
                        conn,
                        self._settings,
                        supermarkets=supermarkets,
                        on_progress=lambda msg: self.call_from_thread(
                            self._append_markup, f"[#A6A38E]{escape(msg)}[/]"
                        ),
                        should_stop=self._stop_event.is_set,
                    )
                self.call_from_thread(
                    self._append_markup,
                    f"[#9BE8B4]Enriquecimento:[/] ean_local={enrich_report.eans_added_local}, "
                    f"ean_off={enrich_report.eans_added_remote}, "
                    f"imagens={enrich_report.images_added}",
                )
            except Exception as exc:  # noqa: BLE001
                self.call_from_thread(
                    self._append_markup,
                    f"[#FF9E9E]Erro ao enriquecer:[/] {escape(str(exc))}",
                )

        if not self._stop_event.is_set():
            self.call_from_thread(
                self._append_markup, "[#9BE8B4]▶ Padronizando produtos ativos…[/]"
            )
            try:
                with get_connection(self.database_path) as conn:
                    init_db(conn)
                    std_report = standardize_active_products(
                        conn,
                        self._settings,
                        supermarkets=supermarkets,
                        on_progress=lambda msg: self.call_from_thread(
                            self._append_markup, f"[#A6A38E]{escape(msg)}[/]"
                        ),
                        should_stop=self._stop_event.is_set,
                    )
                self.call_from_thread(
                    self._append_markup,
                    f"[#9BE8B4]Padronização:[/] produtos={std_report.products_total}, "
                    f"llm={std_report.llm_normalized}, det={std_report.deterministic_normalized}",
                )
            except Exception as exc:  # noqa: BLE001
                self.call_from_thread(
                    self._append_markup,
                    f"[#FF9E9E]Erro ao padronizar:[/] {escape(str(exc))}",
                )

        self.call_from_thread(self._finish_pipeline_worker)

    def _finish_pipeline_worker(self) -> None:
        """Restore TUI idle state and refresh summary after enrichment or standardization."""
        self._exit_busy_state()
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
        self._active_slugs = set(slugs)
        self._enter_busy_state(f"coletando {', '.join(slugs)}…")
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
        self._exit_busy_state()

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
